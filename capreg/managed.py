"""Machine-owned approvals and isolated clients. Never execute an installer from sync.

The catalog expresses desire; receipts are local decisions bound to exact metadata,
installed bytes, machine identity and selected clients. This is not an OS sandbox.
"""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

from .core import RegistryError, canonical, load, resolve
from .operations import atomic_json, digest

CLIENTS = ('paperclip', 'opencode', 'codex', 'claude', 'pi', 'hermes')
RUNTIME_KINDS = ('cli', 'mcp', 'connector', 'skill', 'plugin', 'mod')


def fingerprint(entry):
    return hashlib.sha256(canonical(entry).encode()).hexdigest()


def local_path(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
        raise RegistryError('machine state must use absolute nonsymlink paths')
    if any((p / '.git').exists() for p in path.parents):
        raise RegistryError('machine state must stay outside Git and metadata sync')
    for native in (Path.home()/'.codex', Path.home()/'.config/opencode', Path.home()/'.paperclip', Path.home()/'.claude', Path.home()/'.pi', Path.home()/'.hermes'):
        if path == native or native in path.parents:
            raise RegistryError('managed test state must stay outside active client homes')
    return path


def machine_state(path):
    path = local_path(path)
    if not path.is_file():
        raise RegistryError('initialize this machine before approval')
    state = json.loads(path.read_text())
    if (set(state) != {'schemaVersion', 'machine', 'approvals'} or
            state['schemaVersion'] != 1 or state['machine'] != platform.node() or
            not isinstance(state['approvals'], dict)):
        raise RegistryError('foreign or invalid machine approval ledger')
    return state


def initialize(path):
    path = local_path(path)
    if path.exists():
        machine_state(path)
        return {'initialized': True, 'changed': False}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, 'x', opener=lambda p, f: os.open(p, f, 0o600)) as out:
        out.write(canonical({'schemaVersion': 1, 'machine': platform.node(), 'approvals': {}}))
    return {'initialized': True, 'changed': True}


def installed_files(entry, artifacts=()):
    if entry.get('catalog'):
        raise RegistryError('catalog discovery is metadata only; not installable or executable')
    files = set()
    kind = entry['kind']
    if kind == 'skill':
        locator = entry.get('locator', '')
        if not locator.startswith('file:'):
            raise RegistryError('approve a concrete local SKILL.md; Skillq metadata alone is not installed proof')
        files.add(locator[5:])
    elif kind in ('plugin', 'mod', 'cli'):
        if kind == 'cli' and not entry.get('operations') and entry.get('versionProbe') is not True:
            raise RegistryError('CLI needs reviewed operations or an explicit version probe')
        files.add(entry.get('locator', ''))
    elif kind in ('mcp', 'connector'):
        if entry.get('command'):
            if Path(entry['command']).name in ('npx','npm','pnpm','yarn','bunx','uvx','uv','pip','pip3','sh','bash','zsh','curl','wget'):
                raise RegistryError('install a pinned package locally first; automatic runtime cannot invoke resolvers, installers or shells')
            files.add(entry['command'])
            files.update(arg for arg in entry.get('args', []) if Path(arg).is_absolute() and Path(arg).is_file())
        elif entry.get('runtimeScope')=='host-local':
            from .local_http import endpoint
            endpoint(entry.get('url'))
        elif not entry.get('url', '').startswith('https://'):
            raise RegistryError('hosted approvals require HTTPS')
        if not entry.get('tools'):
            raise RegistryError('reviewed upstream tool allowlist required')
    else:
        raise RegistryError('entry is inventory metadata, not an installable capability')
    files.update(artifacts)
    pins = {}
    for value in sorted(files):
        path = Path(value).expanduser()
        if not path.is_absolute() or not path.is_file():
            raise RegistryError('reviewed installed artifact missing')
        from .importers import checked_path
        checked_path(path)
        pins[str(path)] = digest(path)
    if kind=='skill' and Path(entry['locator'][5:]).name!='SKILL.md':
        raise RegistryError('a concrete installed SKILL.md is required')
    return pins


def approve(doc, path, ident, clients, owner, expected, artifacts=()):
    """Explicit local review/adoption, never installation, download or auth grant."""
    state = machine_state(path)
    entry = doc['capabilities'][ident]
    if fingerprint(entry) != expected or not owner.strip() or len(owner) > 100:
        raise RegistryError('review exact entry fingerprint and explicit ownership first')
    if not clients or not set(clients) <= set(CLIENTS):
        raise RegistryError('explicit supported clients required')
    if entry.get('omissions') or not entry.get('enabled', True):
        raise RegistryError('resolve import omissions before approval')
    if entry.get('portability') == 'native-only' and any(c != entry.get('nativeHarness') for c in clients):
        raise RegistryError('vendor-bound extensions cannot cross harnesses')
    if entry.get('runtimeScope')=='host-local':
        raise RegistryError('use explicit local-activate with reviewed protocol/tool contract')
    pins = installed_files(entry, artifacts)
    receipt = {'entrySha256': expected, 'files': pins, 'clients': sorted(set(clients)),
               'owner': owner, 'provenanceSha256': fingerprint(entry['provenance']),
               'method': 'reviewed-existing-installation', 'enabled': True}
    if state['approvals'].get(ident,{}).get('owner',owner) != owner:
        raise RegistryError('existing approval has a different reviewed owner')
    old = digest(path)
    state['approvals'][ident] = receipt
    return atomic_json(path, state, old)


def readiness(entry, receipt, client):
    if entry.get('catalog'):
        return 'catalog metadata only; separate linking, approval and harness qualification required'
    if not entry.get('enabled', True):
        return 'disabled'
    if entry.get('omissions'):
        return 'import omissions need review'
    if entry.get('portability') == 'native-only' and entry.get('nativeHarness') != client:
        return 'vendor-bound to ' + entry.get('nativeHarness', 'unknown harness')
    if entry.get('platforms') and sys.platform not in entry['platforms']:
        return 'this installed artifact does not support the current platform'
    if entry['kind'] == 'mod':
        return 'native extension API requires its own reviewed harness adapter; metadata preserved'
    if entry['kind']=='plugin' and client=='opencode' and os.environ.get('CAPREG_CLIENT_VERSION','').startswith('2.'):
        return 'OpenCode V2 plugin API needs a separately reviewed native V2 package; V1 module is not loaded'
    if entry['kind'] == 'plugin' and client == 'opencode' and entry.get('extensionApi') not in (None, 'opencode-v1-plugin'):
        return 'installed OpenCode V1 adapter cannot load V2 or foreign extension APIs'
    if entry['kind']=='plugin' and client!='opencode':
        return 'native plugin metadata is not an installed package; use the owning client marketplace workflow'
    if entry['kind']=='plugin' and Path(entry.get('locator','')).suffix not in ('.js','.mjs','.ts'):
        return 'OpenCode V1 needs a reviewed local JS/TS plugin module'
    if entry.get('minimumVersion') and entry['kind'] in ('plugin','mod'):
        version=os.environ.get('CAPREG_CLIENT_VERSION','')
        if not re.fullmatch(r'\d+\.\d+\.\d+',version):
            return 'native client version must be verified by client-prepare before loading this extension'
        if tuple(map(int,version.split('.')))<tuple(map(int,entry['minimumVersion'].split('.'))):
            return 'installed client is below this extension minimumVersion; review a pinned upgrade'
    if not receipt or receipt.get('enabled') is not True or client not in receipt.get('clients', []):
        return 'needs machine-local approval and installation review'
    if receipt.get('entrySha256') != fingerprint(entry):
        return 'metadata or endpoint/OAuth identity changed; re-review and revalidate binding'
    try:
        if installed_files(entry, receipt.get('files', {}).keys()) != receipt['files']:
            return 'installed bytes changed; review upgrade and renew approval'
        for directory, expected_files in receipt.get('trees',{}).items():
            root = Path(directory)
            if root.is_symlink() or any(p.is_symlink() for p in root.rglob('*')):
                return 'installed resource links changed; review upgrade and renew approval'
            current = sorted(str(p.relative_to(root)) for p in root.rglob('*') if p.is_file())
            if current != expected_files:
                return 'installed resource tree changed; review upgrade and renew approval'
        for value, mode in receipt.get('modes',{}).items():
            if Path(value).stat().st_mode & 0o777 != mode:
                return 'installed file modes changed; review upgrade and renew approval'
    except (RegistryError, OSError):
        return 'installed artifacts missing; install a reviewed pinned package locally'
    if entry.get('runtimeScope')=='host-local':
        try:
            if not receipt.get('files'):return 'reviewed local runtime artifacts required'
            from .local_http import check
            check(entry,receipt)
        except (RegistryError,OSError,ValueError,TypeError,KeyError):
            return 'local service inactive, unavailable or contract changed; explicit revalidation required'
    if entry.get('secretRefs'):
        if not entry.get('upstreamIdentity'):
            return 'needs explicit OAuth/account identity binding'
        refs = entry['secretRefs']
        if set(refs) != {'bearer'} or not refs['bearer'].startswith('env:'):
            return 'unsupported protected binding; needs sign-in'
        if not os.environ.get(refs['bearer'][4:]):
            return 'needs sign-in or approved local credential injection'
    if entry.get('availability') == 'missing':
        return 'installation marked missing'
    return None


def approved_entries(doc, path, client):
    state = machine_state(path)
    return {ident: entry for ident, entry in doc['capabilities'].items()
            if entry['kind'] in RUNTIME_KINDS and readiness(entry, state['approvals'].get(ident), client) is None}


def report(doc, path, client):
    state = machine_state(path)
    rows = []
    for ident, entry in sorted(doc['capabilities'].items()):
        metadata = entry['kind'] not in RUNTIME_KINDS
        reason = ('configuration metadata; not a runnable capability' if metadata
                  else readiness(entry, state['approvals'].get(ident), client))
        steps = [o['action'] for o in entry.get('omissions', [])]
        if reason and not steps:
            steps = [('Legacy inference inventory is ignored; configure inference independently in the harness.' if metadata else
                      'Use the owning harness and its native package/authentication flow; no extension API translation.'
                      if entry.get('nativeHarness') and entry.get('nativeHarness') != client
                      else 'Review this entry fingerprint and installed artifacts, then use machine-approve for this client.')]
        rows.append({'id': ident, 'kind': entry['kind'], 'entrySha256': fingerprint(entry),
                     'status': 'metadata' if metadata else 'blocked' if reason else 'ready', 'reason': reason,
                     'nextSteps': steps, 'generated': False, 'verified': False,
                     'runtime': 'configuration-metadata' if metadata else ('host-local-http' if entry.get('runtimeScope')=='host-local' else 'hosted-api' if entry.get('url') else 'local-runtime')
                     if entry['kind'] in ('mcp', 'connector', 'cli') else 'vendor-extension'
                     if entry['kind'] in ('plugin', 'mod') else 'shared-instructions'})
    return {'client': client, 'inventoryEntries': len(rows), 'entries': rows,
            'ready': sum(row['status'] == 'ready' for row in rows), 'verified': False}


def revoke(path, ident):
    state = machine_state(path); old = digest(path)
    state['approvals'][ident]['enabled'] = False
    return atomic_json(path, state, old)


def rollback(path, backup, expected):
    path=local_path(path);backup=local_path(backup)
    if (backup.parent!=path.parent or not backup.name.startswith(path.name+'.backup-')
            or backup.name != path.name+'.backup-'+digest(backup)[:16]):
        raise RegistryError('exact content-addressed backup for this ledger required')
    previous=machine_state(backup)
    return atomic_json(path,previous,expected)


def reconcile(paths, target, candidate, ident, owner, expected):
    """Reviewed local-to-global adoption; no deletion, overwrite or automatic trust."""
    target = Path(target).resolve()
    if target not in [Path(p).resolve() for p in paths]:
        raise RegistryError('ownership target must be an explicit input layer')
    documents = [load(p) for p in paths]
    source = load(candidate)
    if set(source['capabilities']) != {ident} or source.get('profiles') or source.get('defaults'):
        raise RegistryError('candidate must contain exactly one entry and no exposure/default edits')
    entry = source['capabilities'][ident]
    if not owner.strip() or fingerprint(entry) != expected:
        raise RegistryError('explicit owner and reviewed candidate fingerprint required')
    current = resolve(documents)['capabilities'].get(ident)
    if current is not None and current != entry:
        raise RegistryError('existing owned entry conflicts; review a separate explicit metadata edit')
    index = [Path(p).resolve() for p in paths].index(target)
    if documents[index]['layer'] != 'global':
        raise RegistryError('reconcile adoption requires the global ownership layer')
    old = digest(target)
    if current is None:
        entry = deepcopy(entry)
        entry['owner'] = owner
    documents[index]['capabilities'][ident] = entry
    resolve(documents)
    result = atomic_json(target, documents[index], old)
    return {**result, 'owner': owner, 'machineApproved': False, 'exposureChanged': False}


def runtime_env_config(config,client,major,refs):
    allowed={'CAPREG_CLIENT_SETUP','CAPREG_COMPOSIO_STATE','CAPREG_COMPOSIO_BINDING','CAPREG_COMPOSIO_SESSION_FILE','CAPREG_PROPOSAL_DIR'}
    if set(refs)-allowed:raise RegistryError('runtime discovery accepts local path references only')
    clean={k:str(local_path(v)) for k,v in refs.items()}
    if not clean:return config
    if client=='codex':block=config['mcp_servers']['capability_registry'];field='env'
    elif major==2:block=config['mcp']['servers']['capability_registry'];field='environment'
    else:block=config['mcp']['capability_registry'];field='environment'
    if clean:block.setdefault(field,{}).update(clean)
    return config


def prepare(doc, paths, ledger, client, profile, sdk, executable, out, tool_only=False, opencode_major=1,runtime_env=None):
    """Create a new isolated preview and launcher, without editing native configuration."""
    from .runtime import mcp_command
    ledger = str(local_path(ledger))
    machine_state(ledger)
    if doc['profiles'][profile]['harness'] != client or not doc['profiles'][profile].get('approvedInstalled'):
        raise RegistryError('explicit approvedInstalled profile required')
    binary = Path(executable).expanduser().resolve()
    if not binary.is_file():
        raise RegistryError('installed client executable required')
    from .runtime import _minimal_env
    with tempfile.TemporaryDirectory(prefix='capreg-version-') as scratch:
        probe_env=_minimal_env()
        probe_env.update({name:scratch for name in ('HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME','XDG_STATE_HOME')})
        probe = subprocess.run([str(binary),'--version'],env=probe_env,capture_output=True,text=True,timeout=15)
    found = re.search(r'(\d+)\.(\d+)\.(\d+)',probe.stdout)
    if probe.returncode or not found:
        raise RegistryError('installed client version could not be verified')
    version = found.group(0)
    if opencode_major not in (1,2):raise RegistryError('select OpenCode major 1 or 2')
    if client=='codex' and opencode_major!=1:raise RegistryError('OpenCode version selection applies only to OpenCode-backed clients')
    if client in ('opencode','paperclip') and int(found.group(1)) != opencode_major:
        raise RegistryError('selected OpenCode major does not match the reviewed installed binary')
    from .inference_boundary import warn_legacy
    warn_legacy(doc)
    target = local_path(out)
    if target.exists():
        raise RegistryError('use a new isolated output directory')
    # Resolve and validate before creating the output directory.
    env_before = os.environ.get('CAPREG_MACHINE_STATE')
    version_before = os.environ.get('CAPREG_CLIENT_VERSION')
    os.environ['CAPREG_MACHINE_STATE'] = ledger
    os.environ['CAPREG_CLIENT_VERSION'] = version
    try:
        command = mcp_command(paths, profile, sdk)
        if client in ('opencode', 'paperclip'):
            from .clients import opencode_config
            config = opencode_config(doc, paths, profile, sdk, tool_only=tool_only,major=opencode_major)
        else:
            config = {'mcp_servers': {'capability_registry': {'command': command[0], 'args': command[1:],
                       'env': {'CAPREG_MACHINE_STATE': ledger, 'CAPREG_READ_ONLY_CEILING': '1'}}}}
        status = report(doc, ledger, client)
        runtime_env_config(config,client,opencode_major,runtime_env or {})
    finally:
        if env_before is None: os.environ.pop('CAPREG_MACHINE_STATE', None)
        else: os.environ['CAPREG_MACHINE_STATE'] = env_before
        if version_before is None: os.environ.pop('CAPREG_CLIENT_VERSION',None)
        else: os.environ['CAPREG_CLIENT_VERSION']=version_before
    target.mkdir(mode=0o700, parents=True)
    for directory in ('workspace', 'config', 'data', 'cache', 'state', 'codex-home'):
        (target / directory).mkdir(mode=0o700)
    manifest = {'schemaVersion': 1, 'client': client, 'profile': profile, 'ledger': ledger,
                'configs': [str(Path(p).expanduser().resolve()) for p in paths],
                'sdk': str(Path(sdk).expanduser().resolve()), 'executable': str(binary),
                'executableSha256': digest(binary), 'root': str(Path(__file__).resolve().parents[1]),
                'toolOnly': tool_only, 'clientVersion': version,
                'platform': sys.platform,'opencodeMajor':opencode_major,'runtimeHome':str(Path.home())}
    if runtime_env:manifest['runtimeEnvRefs']=runtime_env
    if client=='paperclip':manifest['paperclipIntegration']='legacy opencode_local; Runner qualification is separate'
    (target / 'manifest.json').write_text(canonical(manifest))
    (target / 'config.preview.json').write_text(canonical(config))
    for row in status['entries']:
        row['generated'] = row['status'] == 'ready'
        row['verified'] = False
    (target / 'status.json').write_text(canonical(status))
    (target / 'status.baseline.json').write_text(canonical(status))
    (target / 'config.diff').write_text('Create isolated configuration only; existing native files: zero edits.\n' +
                                      '+ ' + canonical(config).replace('\n', '\n+ '))
    launcher = ('#!' + sys.executable + '\nimport sys\nsys.path.insert(0, ' + repr(manifest['root']) + ')\n'
                'from capreg.managed import launch\nraise SystemExit(launch(' + repr(str(target / 'manifest.json')) + ', sys.argv[1:]))\n')
    (target / 'start').write_text(launcher); (target / 'start').chmod(0o700)
    return {'directory': str(target), 'start': str(target / 'start'), 'nativeConfigEdits': False,
            'ready': status['ready'], 'requiresRestart': 'new client process; registry operations reload approvals on every call'}


def launch(manifest_path, arguments):
    from .runtime import mcp_command
    path = local_path(manifest_path)
    m = json.loads(path.read_text()); target = path.parent
    runtime_pins(m)
    if digest(m['executable']) != m['executableSha256']:
        raise RegistryError('client upgraded; review and regenerate isolated setup')
    if m['client'] in ('opencode','paperclip') and m.get('clientVersion') and int(m['clientVersion'].split('.')[0])!=m.get('opencodeMajor',1):
        raise RegistryError('manifest version family does not match its pinned client')
    doc = resolve([load(p) for p in m['configs']])
    env = os.environ.copy()
    env.update({'CAPREG_MACHINE_STATE': m['ledger'], 'CAPREG_READ_ONLY_CEILING': '1',
                'CAPREG_CLIENT_VERSION':m.get('clientVersion','')})
    if m['client'] in ('opencode', 'paperclip'):
        from .clients import opencode_config
        old = os.environ.get('CAPREG_MACHINE_STATE')
        old_version=os.environ.get('CAPREG_CLIENT_VERSION')
        os.environ['CAPREG_MACHINE_STATE'] = m['ledger']
        os.environ['CAPREG_CLIENT_VERSION']=m.get('clientVersion','')
        try:
            config = opencode_config(doc, m['configs'], m['profile'], m['sdk'], tool_only=m.get('toolOnly',False),major=m.get('opencodeMajor',1),runtime_home=m.get('runtimeHome'))
            runtime_env_config(config,m['client'],m.get('opencodeMajor',1),m.get('runtimeEnvRefs',{}))
        finally:
            if old is None: os.environ.pop('CAPREG_MACHINE_STATE', None)
            else: os.environ['CAPREG_MACHINE_STATE'] = old
            if old_version is None:os.environ.pop('CAPREG_CLIENT_VERSION',None)
            else:os.environ['CAPREG_CLIENT_VERSION']=old_version
        from .clients import merge_capability_config
        config = merge_capability_config(json.loads(env.get('OPENCODE_CONFIG_CONTENT', '{}')), config, m.get('opencodeMajor', 1))
        for name, directory in [('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'),
                                ('XDG_CACHE_HOME', 'cache'), ('XDG_STATE_HOME', 'state'),
                                ('OPENCODE_CONFIG_DIR', 'config')]:
            env[name] = str(target / directory)
        env['OPENCODE_CONFIG_CONTENT'] = canonical(config)
        command = [m['executable'], *arguments]
        if m.get('opencodeMajor',1)==2:
            if any(a=='--server' or a.startswith('--server=') or a=='--service' for a in arguments) or (arguments and arguments[0]=='service'):
                raise RegistryError('isolated V2 setup cannot attach or manage a background service')
            home=target/'home';home.mkdir(mode=0o700,exist_ok=True);env['HOME']=str(home)
            env['OPENCODE_DISABLE_CLAUDE_CODE']='true'
            # V2's default connects to a background service. Private server is mandatory.
            if not arguments or arguments[0]!='serve':command=[m['executable'],'--standalone',*arguments]
    elif m['client'] == 'codex':
        from .codexinstall import toml_value
        server = mcp_command(m['configs'], m['profile'], m['sdk'])
        config = ('sandbox_mode = "read-only"\n[features]\napps = false\nplugins = false\n'
                  '[mcp_servers.capability_registry]\ncommand = ' + toml_value(server[0]) + '\nargs = ' + toml_value(server[1:]) + '\n')
        checked=runtime_env_config({'mcp_servers':{'capability_registry':{}}},'codex',1,m.get('runtimeEnvRefs',{}))
        refs={'CAPREG_MACHINE_STATE':m['ledger'],'CAPREG_READ_ONLY_CEILING':'1',**checked['mcp_servers']['capability_registry'].get('env',{})}
        config += 'env = ' + toml_value(refs) + '\n'
        file = target / 'codex-home/config.toml'
        if file.exists():
            import tomllib
            existing = tomllib.loads(file.read_text())
            expected = tomllib.loads(config)
            if existing.get('mcp_servers', {}).get('capability_registry') != expected['mcp_servers']['capability_registry']:
                raise RegistryError('isolated registry MCP binding changed; review before replacing')
            if existing.get('sandbox_mode') != expected['sandbox_mode'] or any(
                    existing.get('features', {}).get(key) != value for key, value in expected['features'].items()):
                raise RegistryError('isolated managed safety settings changed; review before replacing')
            # All harness-owned inference settings and comments remain byte-for-byte intact.
        if not file.exists(): file.write_text(config); file.chmod(0o600)
        env['CODEX_HOME'] = str(target / 'codex-home')
        command = [m['executable'], *arguments]
    else:
        raise RegistryError('Paperclip uses its existing adapter and generated MCP fragment')
    # Replace the launcher so client timeouts/signals reach the client itself.
    os.chdir(target / 'workspace')
    os.execve(command[0], command, env)


def runtime_pins(manifest):
    for value,sha in manifest.get('operatorRuntimePins',{}).items():
        if not Path(value).is_file() or digest(value)!=sha:
            raise RegistryError('reviewed registry adapter/SDK bytes changed; regenerate isolated operator setup')
