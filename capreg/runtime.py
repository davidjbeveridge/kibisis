"""Opt-in, profile-scoped native adapters. No config writes or credential handling."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .core import RegistryError, validate


def exposed(doc, profile):
    validate(doc, resolved=True)
    selected = doc.get('profiles', {}).get(profile)
    if not selected:
        raise RegistryError('unknown exposure profile')
    if selected.get('approvedInstalled'):
        from .managed import approved_entries
        ledger = os.environ.get('CAPREG_MACHINE_STATE')
        if not ledger:
            raise RegistryError('machine-local approval ledger required for automatic exposure')
        return approved_entries(doc, ledger, selected['harness'])
    return {ident: doc['capabilities'][ident] for ident in selected['expose']
            if doc['capabilities'][ident].get('enabled', True)
            and (doc['capabilities'][ident].get('portability')!='native-only'
                 or doc['capabilities'][ident].get('nativeHarness')==selected['harness'])}


def call_tool(doc, profile, name, arguments):
    if not isinstance(arguments, dict):
        raise RegistryError('tool arguments must be an object')
    if name in ('catalog_search','catalog_describe'):
        from .catalog import rows
        if name=='catalog_search' and set(arguments)<= {'query'}:
            return rows(doc,profile,arguments.get('query',''))
        if name=='catalog_describe' and set(arguments)=={'id'}:
            return rows(doc,profile,ident=arguments['id'])
        raise RegistryError('invalid catalog arguments')
    if name=='catalog_propose':
        from .proposals import stage
        if set(arguments)!={'id','entry'}:raise RegistryError('invalid proposal arguments')
        return stage(doc,profile,arguments['id'],arguments['entry'])
    if name=='runtime_policy' and not arguments:
        try:caps=exposed(doc,profile)
        except RegistryError:caps={}
        selected=doc.get('profiles',{}).get(profile,{})
        return {'cliReadOnly':all(op.get('readOnly') is True for e in caps.values() if e['kind']=='cli' for op in e.get('operations',{}).values()),
                'composioCatalog':selected.get('catalogAdapters')==['composio'],
                'sharedCatalog':selected.get('catalogAccess') is True,
                'proposals':selected.get('canPropose') is True and bool(os.environ.get('CAPREG_PROPOSAL_DIR')),
                'upstreamReadOnly':all(e.get('readOnly') is True for e in caps.values() if e['kind'] in ('mcp','connector'))}
    caps = exposed(doc, profile)
    if not isinstance(arguments, dict):
        raise RegistryError('tool arguments must be an object')
    if name == 'connector_catalog_search' and set(arguments) <= {'query'}:
        from .composio_catalog import search as catalog_search,runtime_observations
        # Do not touch protected local state unless this profile explicitly opts in.
        if doc['profiles'][profile].get('catalogAdapters')!=['composio']:
            raise RegistryError('profile has not opted into the Composio metadata catalog')
        rows,blocker=runtime_observations()
        return catalog_search(doc,profile,arguments.get('query',''),rows,blocker)
    if name == 'capability_search' and set(arguments) <= {'query', 'limit'}:
        from .discovery import search_exposed
        return search_exposed(caps, arguments.get('query', ''), arguments.get('limit'))
    if name in ('capability_execute', 'skill_read', 'upstream_tools', 'upstream_call'):
        from .operations import execute_cli, read_skill, upstream
        entry = caps.get(arguments.get('id'), {})
        if not entry or not entry.get('enabled', True):
            raise RegistryError('capability is not exposed')
        if name == 'capability_execute' and set(arguments) <= {'id', 'operation', 'inputs'}:
            if (os.environ.get('CAPREG_READ_ONLY_CEILING')=='1' or doc['profiles'][profile].get('approvedInstalled')) and entry.get('operations',{}).get(arguments.get('operation'),{}).get('readOnly') is not True:
                raise RegistryError('saved native integration permits only declared read-only CLI operations')
            return execute_cli(entry, arguments.get('operation'), arguments.get('inputs'))
        if name == 'skill_read' and set(arguments) == {'id'}:
            if entry.get('locator', '').startswith('skillq:') and entry.get('skillqContract'):
                from .skillq import SkillqAdapter
                return SkillqAdapter.load(entry['skillqContract']).read(entry['locator'][7:])
            return read_skill(entry)
        if name in ('upstream_tools', 'upstream_call'):
            if name == 'upstream_call' and (os.environ.get('CAPREG_READ_ONLY_CEILING') == '1' or doc['profiles'][profile].get('approvedInstalled')) and entry.get('readOnly') is not True:
                raise RegistryError('automatic exposure permits only reviewed read-only upstream operations')
            allowed={'id'} if name=='upstream_tools' else {'id','tool','arguments'}
            if not set(arguments)<=allowed or (name=='upstream_call' and (not isinstance(arguments.get('tool'),str) or not isinstance(arguments.get('arguments',{}),dict))):
                raise RegistryError('invalid upstream arguments')
            sdk = os.environ.get('CAPREG_SDK_ROOT')
            if not sdk:
                raise RegistryError('SDK root required')
            return upstream(entry, sdk, 'list' if name == 'upstream_tools' else 'call', arguments.get('tool'), arguments.get('arguments'), client=doc['profiles'][profile]['harness'])
        raise RegistryError('invalid tool arguments')
    if name == 'cli_version' and set(arguments) == {'id'}:
        entry = caps.get(arguments['id'], {})
        if entry.get('kind') != 'cli' or entry.get('versionProbe') is not True or entry.get('omissions'):
            raise RegistryError('CLI version probe must be explicitly enabled in the exposed profile')
        executable = Path(entry.get('locator', '')).expanduser()
        if not executable.is_absolute() or not executable.is_file():
            raise RegistryError('reviewed executable unavailable')
        # Only the fixed version invocation. No model-provided args, shell, cwd or env mapping.
        result = subprocess.run([str(executable), '--version'], capture_output=True, text=True,
                                timeout=10, env=_minimal_env())
        if result.returncode:
            raise RegistryError('CLI version probe failed; diagnostic output suppressed')
        # No arbitrary CLI stdout goes to the client. Accept version grammar only.
        import re
        output = result.stdout.strip()
        if not re.fullmatch(r'(?:Python |node |v)?[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-+][A-Za-z0-9.-]+)?', output):
            raise RegistryError('CLI returned unexpected version output; suppressed')
        return {'id': arguments['id'], 'version': output, 'executed': True}
    raise RegistryError('unknown tool or invalid arguments')


def _minimal_env():
    # No credential values are fetched or copied. These names support local runtime lookup only.
    return {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'SYSTEMROOT') if key in os.environ}


def mcp_command(configs, profile, sdk_root, node=None):
    sdk = Path(sdk_root).expanduser().resolve()
    for relative in ('server/mcp.js', 'server/stdio.js', 'client/index.js', 'client/stdio.js'):
        if not (sdk / 'dist/esm' / relative).is_file():
            raise RegistryError('installed MCP SDK required; no automatic software installation')
    executable = node or shutil.which('node')
    if not executable:
        raise RegistryError('Node executable unavailable')
    script = Path(__file__).with_name('mcp_server.mjs')
    # New native plans generated by a versioned Kibisis install resolve
    # through current, rather than retaining a particular immutable release.
    from .kib_install import root as kib_root
    stable = kib_root()/'current/capreg/mcp_server.mjs'
    if stable.is_file() and stable.resolve() == script.resolve():
        script = stable
    return [executable, str(script), str(sdk),
            sys.executable, profile, *[str(Path(path).expanduser().resolve()) for path in configs]]


def codex_command(configs, profile, sdk_root, codex=None, model=None):
    """Invocation-scoped MCP config. Native Codex owns its authentication."""
    if model is not None:
        raise RegistryError('configure the model in the harness; registry model selection is retired')
    executable = codex or shutil.which('codex')
    if not executable:
        raise RegistryError('Codex executable unavailable')
    server = mcp_command(configs, profile, sdk_root)
    # Inline TOML table contains paths and metadata only. Existing config remains untouched.
    table = '{command=' + json.dumps(server[0]) + ',args=' + json.dumps(server[1:]) + '}'
    if os.environ.get('CAPREG_MACHINE_STATE'):
        table = table[:-1] + ',env={CAPREG_MACHINE_STATE=' + json.dumps(os.environ['CAPREG_MACHINE_STATE']) + ',CAPREG_READ_ONLY_CEILING="1"}}'
    command = [executable, 'exec', '--ephemeral', '--skip-git-repo-check',
               '--json', '-c', 'mcp_servers.capability_registry=' + table]
    return command


def codex_probe(doc, configs, profile, sdk_root, ident, execute=False, model=None, project=None):
    from .inference_boundary import warn_legacy
    warn_legacy(doc)
    if model is not None:
        raise RegistryError('configure the model in the harness; registry model selection is retired')
    caps = exposed(doc, profile)
    if doc['profiles'][profile]['harness'] != 'codex':
        raise RegistryError('Codex integration requires a Codex profile')
    if caps.get(ident, {}).get('versionProbe') is not True:
        raise RegistryError('probe capability is not opted in')
    command = codex_command(configs, profile, sdk_root, model=model)
    if not execute:
        return {'execute': False, 'argv': command,
                'probe': ident, 'configWrites': False, 'auth': 'native Codex; no credential copying'}
    prompt = (f'Use only the capability_registry MCP server to call cli_version with id {json.dumps(ident)}. '
              'Do not use shell, browser, other tools, read files or inspect credentials. '
              'Then respond with the version. This is a bounded integration check.')
    try:
        result = subprocess.run(command + [prompt], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise RegistryError('Codex probe timed out; raw output suppressed') from None
    # Do not persist/echo native logs, model text, authentication diagnostics or tool payloads.
    matched = 0
    success = False
    event_types = set()
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get('type')
        if event_type in ('thread.started', 'turn.started', 'turn.completed', 'turn.failed', 'item.started', 'item.completed'):
            event_types.add(event_type)
        item = event.get('item', {})
        if event_type == 'item.completed' and isinstance(item, dict) and item.get('type') == 'mcp_tool_call':
            if item.get('server') == 'capability_registry' and item.get('tool') == 'cli_version' and item.get('arguments') == {'id': ident}:
                matched += 1
                success = success or (item.get('status') == 'completed' and item.get('error') is None and not (item.get('result') or {}).get('isError', False))
    return {'executed': True, 'client': 'codex', 'exitCode': result.returncode,
            'events': sorted(event_types), 'matchingToolCalls': matched,
            'toolSucceeded': success, 'verified': result.returncode == 0 and success,
            'rawOutput': 'suppressed; never persisted', 'configWrites': False}
