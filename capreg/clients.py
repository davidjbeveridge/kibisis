"""Invocation-scoped client configuration. Existing client files remain untouched."""
import json
from pathlib import Path
import shutil
from .core import RegistryError
from .inference_boundary import warn_legacy
from .runtime import exposed, mcp_command


def opencode_config(doc, configs, profile, sdk_root, project=None, tool_only=False, major=1, runtime_home=None):
    if major not in (1,2):raise RegistryError('select OpenCode major 1 or 2 explicitly')
    caps = exposed(doc, profile)
    if doc['profiles'][profile]['harness'] not in ('opencode', 'paperclip'):
        raise RegistryError('OpenCode or Paperclip-on-OpenCode profile required')
    warn_legacy(doc)
    command = mcp_command(configs, profile, sdk_root)
    if major==2:
        import os
        result={'$schema':'https://opencode.ai/config.json',
                'mcp':{'servers':{'capability_registry':{'type':'local','command':command,
                       'codemode':False,'timeout':{'catalog':45000,'execution':45000},
                       'environment':{'HOME':runtime_home or str(Path.home()),'CAPREG_READ_ONLY_CEILING':'1',
                                      **{k:os.environ[k] for k in ('CAPREG_MACHINE_STATE','CAPREG_CLIENT_VERSION') if k in os.environ}}}}},
                'plugins':[],'update':'disable','snapshots':False,
                'permissions':[{'action':'external_directory','resource':'*','effect':'ask'}]}
        if tool_only:
            result['permissions']=[{'action':'*','resource':'*','effect':'deny'},
                                   {'action':'capability_registry_*','resource':'*','effect':'allow'}]
        # V1 plugin files are deliberately never handed to the incompatible V2 API.
        return result
    plugins = []
    for entry in caps.values():
        if entry['kind'] == 'plugin' and entry.get('nativeHarness') == 'opencode' and not entry.get('omissions'):
            path = Path(entry.get('locator', '')).expanduser().resolve()
            if not path.is_file() or path.suffix not in ('.js', '.mjs', '.ts'):
                raise RegistryError('native plugin file missing')
            plugins.append(path.as_uri())
    result = {'$schema':'https://opencode.ai/config.json',
            'mcp':{'capability_registry':{'type':'local','command':command,'enabled':True,'timeout':45000}},
            'plugin':plugins,
            'permission':{'bash':'deny','edit':'deny','read':'deny','glob':'deny','grep':'deny','webfetch':'deny','websearch':'deny','task':'deny'},
            'tools':{'bash':False,'edit':False,'write':False,'read':False,'glob':False,'grep':False,'webfetch':False,'websearch':False,'task':False,'todowrite':False,'todoread':False},
            'autoupdate':False}
    if not tool_only:
        result.pop('tools');result.pop('permission')
    return result


def codex_local_args(doc, configs, profile, sdk_root, project=None):
    """Compatibility name: capability-only arguments; inference belongs to Codex."""
    exposed(doc, profile)
    if doc['profiles'][profile]['harness'] not in ('codex','paperclip'):
        raise RegistryError('Codex or Paperclip profile required')
    warn_legacy(doc)
    server=mcp_command(configs,profile,sdk_root)
    table='{command='+json.dumps(server[0])+',args='+json.dumps(server[1:])+'}'
    return ['--ephemeral','--skip-git-repo-check','--sandbox','read-only',
            '-c','mcp_servers.capability_registry='+table]


def _scope(doc, project):
    """Legacy compatibility hook: capability setup has no inference billing scope."""
    warn_legacy(doc)


def client_command(doc, configs, profile, sdk_root, client, executable=None, project=None):
    """Build a capability invocation using the harness's own inference settings."""
    if doc.get('profiles',{}).get(profile,{}).get('harness') != client:
        raise RegistryError('profile/client mismatch')
    warn_legacy(doc)
    if client=='codex':
        binary=executable or shutil.which('codex')
        if not binary:raise RegistryError('Codex executable unavailable')
        return [binary,'exec','--json',*codex_local_args(doc,configs,profile,sdk_root,project)]
    if client=='opencode':
        binary=executable or shutil.which('opencode')
        if not binary:raise RegistryError('OpenCode executable unavailable; supply --executable')
        return [binary,'run','--format','json']
    raise RegistryError('unsupported runnable client')


def run_client(doc, configs, profile, sdk_root, client, arguments, executable=None, project=None):
    import os,subprocess
    command=client_command(doc,configs,profile,sdk_root,client,executable,project)
    env=os.environ.copy()
    if client=='opencode':
        # The older invocation helper inherits user state. V2 must use its owned
        # isolated launcher, never silently start/attach its default service here.
        binary=Path(shutil.which(command[0]) or command[0])
        if binary.is_file():
            import re,tempfile
            from .runtime import _minimal_env
            with tempfile.TemporaryDirectory(prefix='capreg-version-') as scratch:
                probe_env=_minimal_env();probe_env.update({k:scratch for k in ('HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME','XDG_STATE_HOME')})
                probe=subprocess.run([str(binary),'--version'],env=probe_env,capture_output=True,text=True,timeout=15)
            match=re.search(r'(\d+)\.\d+\.\d+',probe.stdout)
            if probe.returncode or not match or int(match.group(1))!=1:
                raise RegistryError('use client-prepare with explicit major and isolated state for OpenCode V2')
        previous=json.loads(env.get('OPENCODE_CONFIG_CONTENT','{}'))
        config=opencode_config(doc,configs,profile,sdk_root,project)
        env['OPENCODE_CONFIG_CONTENT']=json.dumps(merge_capability_config(previous,config))
    return subprocess.call(command+arguments,env=env)


def merge_capability_config(previous, config, major=1):
    """Merge at invocation only; never export or persist operator inference settings."""
    from .core import merge
    if not isinstance(previous, dict):
        raise RegistryError('operator inline configuration must be an object')
    servers = previous.get('mcp', {})
    if not isinstance(servers, dict):
        raise RegistryError('operator MCP configuration must be an object')
    if major == 2:
        servers = servers.get('servers', {})
        if not isinstance(servers, dict):
            raise RegistryError('operator MCP servers must be an object')
    if 'capability_registry' in servers:
        raise RegistryError('existing invocation registry namespace conflict')
    key = 'plugins' if major == 2 else 'plugin'
    plugins = previous.get(key, [])
    if not isinstance(plugins, list):
        raise RegistryError('existing inline plugins must be an array')
    # Canonical identities avoid /var versus /private/var duplicate plugin loads.
    from urllib.parse import urlsplit, unquote
    def identity(plugin):
        if isinstance(plugin, str) and plugin.startswith('file://'):
            parsed = urlsplit(plugin)
            if parsed.netloc in ('', 'localhost') and not parsed.query and not parsed.fragment:
                return Path(unquote(parsed.path)).expanduser().resolve().as_uri()
        return plugin
    config = dict(config)
    combined = []
    identities = []
    for plugin in [*plugins, *config.get(key, [])]:
        resolved = identity(plugin)
        if resolved not in identities:
            combined.append(plugin)
            identities.append(resolved)
    config[key] = combined
    return merge(previous, config)
