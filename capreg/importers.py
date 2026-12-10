"""Read-only, allowlist-based configuration import. Never read credential stores."""
import json
from pathlib import Path
import re
import shutil
import tomllib
from urllib.parse import urlsplit

from .core import RegistryError

SAFE_ID = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,79}')
ENV_NAME = re.compile(r'[A-Z_][A-Z0-9_]{0,100}')
DENIED_PARTS = {'auth.json', 'credentials', 'credentials.json', 'keychain', '.env', 'secrets', 'secrets.json'}


def safe_url(value):
    """Only origins and common protocol paths; token-bearing URL is omitted entirely."""
    if not isinstance(value, str):
        return None
    try:
        p = urlsplit(value)
        if (p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or
                p.query or p.fragment or p.path not in ('', '/', '/mcp', '/sse', '/v1', '/v1/', '/v1beta/openai', '/v1beta/openai/')):
            return None
        # Reject whitespace and delimiters, require a valid port when present.
        p.port
        if re.search(r'[\s\\"<>]', value):
            return None
        return value
    except ValueError:
        return None


def _id(value, fallback):
    return value if isinstance(value, str) and SAFE_ID.fullmatch(value) else fallback


def _entry(kind, name, source):
    return {'kind': kind, 'title': name, 'portability': 'portable',
            'provenance': {'source': source, 'method': 'read-only-allowlist'}, 'omissions': []}


def _omit(entry, field, action):
    # Field names are constants, never arbitrary input or exception messages.
    entry['omissions'].append({'field': field, 'action': action})


def checked_path(path):
    """Reject known credential-store paths before any file is opened."""
    path = Path(path).expanduser()
    resolved = path.resolve()
    if any(part.lower() in DENIED_PARTS or 'keychain' in part.lower() or part.lower().endswith(('.key', '.pem')) for part in resolved.parts):
        raise RegistryError('credential files are outside import scope')
    return path


def import_config(path):
    path = checked_path(path)
    resolved = path.resolve()
    supported = ('config.toml', 'config.yaml', 'mcp.json', '.mcp.json', 'settings.json', 'providers.json', 'plugins.json')
    if path.name not in supported or resolved.name not in supported:

        raise RegistryError('unsupported filename; only nonsecret configuration filenames allowed')
    if 'config.yaml' in (path.name, resolved.name):
        try:
            from .hermes_yaml import parse_servers
            with path.open('rb') as stream:
                raw = stream.read(1_000_001)
            if len(raw) > 1_000_000:
                raise RegistryError('bounded Hermes configuration required')
            servers = parse_servers(raw)
        except (OSError, ValueError, UnicodeError, RegistryError):
            raise RegistryError('configuration could not be parsed; source text suppressed') from None
        return import_data({'mcp_servers': servers}, path.name)
    try:
        raw = path.read_bytes()
        data = tomllib.loads(raw.decode()) if path.suffix == '.toml' else json.loads(raw)
    except (OSError, ValueError, UnicodeError):
        raise RegistryError('configuration could not be parsed; source text suppressed') from None
    return import_data(data, path.name)


def import_data(data, source='config.toml'):
    if not isinstance(data, dict):
        raise RegistryError('configuration must be an object')
    caps = {}
    servers = data.get('mcp_servers', data.get('mcpServers', {}))
    if not isinstance(servers, dict):
        raise RegistryError('MCP definitions must be an object')
    for index, (name, config) in enumerate(sorted(servers.items())):
        if not isinstance(config, dict):
            continue
        ident = 'mcp.' + _id(name, f'unknown-{index}')
        e = _entry('mcp', ident, source)
        e['enabled'] = (config.get('enabled', True) is True and
                        config.get('disabled', False) is not True)
        if 'url' in config:
            url = safe_url(config['url'])
            if url:
                e['url'] = url
            else:
                _omit(e, 'url', 'Supply a reviewed endpoint without credentials, query, fragment or opaque path.')
        if 'command' in config:
            command = config['command']
            # Command only, never shell expressions. Wrapper classification precedes portability.
            if isinstance(command, str) and re.fullmatch(r'[~/A-Za-z0-9_.+-]+', command):
                e['command'] = command
            else:
                _omit(e, 'command', 'Supply an explicit executable path; shell expressions are not imported.')
        for field in ('args', 'env', 'http_headers', 'headers', 'env_http_headers'):
            if config.get(field):
                _omit(e, field, 'Values omitted; review original locally and declare only nonsecret arguments or secret references.')
        refs = {}
        for item in config.get('env_vars', []) if isinstance(config.get('env_vars', []), list) else []:
            if isinstance(item, str) and ENV_NAME.fullmatch(item):
                refs[item] = 'env:' + item
        bearer = config.get('bearer_token_env_var')
        if isinstance(bearer, str) and ENV_NAME.fullmatch(bearer):
            refs['bearer'] = 'env:' + bearer
        if refs:
            e['secretRefs'] = refs
        known = {'url', 'command', 'enabled', 'disabled', 'args', 'env', 'env_vars', 'bearer_token_env_var', 'http_headers', 'headers', 'env_http_headers', 'startup_timeout_sec', 'tool_timeout_sec'}
        if set(config) - known:
            _omit(e, 'unrecognized-fields', 'Additional fields omitted; review locally.')
        if name in ('node_repl', 'paperclip') or 'codex-subscription' in e.get('command', ''):
            e.update(portability='native-only', nativeHarness='codex')
            _omit(e, 'runtime-binding', 'Keep runtime/run-scoped setup in its native harness.')
        if not e['omissions']:
            del e['omissions']
        caps[ident] = e
    providers = data.get('model_providers', data.get('providers', {}))
    if isinstance(providers, dict):
        for index, (name, config) in enumerate(sorted(providers.items())):
            if not isinstance(config, dict):
                continue
            ident = 'provider.' + _id(name, f'unknown-{index}')
            e = _entry('provider', ident, source)
            e.update(auth='reference', credentialStatus='unverified', accountScope='global')
            endpoint = safe_url(config.get('base_url', config.get('endpoint')))
            if endpoint:
                e['endpoint'] = endpoint
            elif 'base_url' in config or 'endpoint' in config:
                _omit(e, 'endpoint', 'Supply reviewed credential-free endpoint.')
            env = config.get('env_key')
            if isinstance(env, str) and ENV_NAME.fullmatch(env):
                e['secretRefs'] = {'apiKey': 'env:' + env}
            _omit(e, 'provider-settings', 'Imported metadata only; verify account scope, credential reference and protocol before routing.')
            caps[ident] = e
    # Marketplace plugin IDs and source locators only; never flatten into MCP/skill entries.
    plugins = data.get('plugins', {})
    if isinstance(plugins, dict):
        for index, (name, config) in enumerate(sorted(plugins.items())):
            plugin_id = name if isinstance(name, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.@/-]{0,199}', name) else f'unknown-{index}'
            ident = 'plugin.' + plugin_id
            e = _entry('plugin', ident, source)
            e.update(portability='native-only', nativeHarness='codex')
            e['provenance']['pluginId'] = plugin_id
            if '@' in plugin_id:
                e['provenance']['marketplace'] = plugin_id.rsplit('@', 1)[1]
            if isinstance(config, dict):
                e['enabled']=config.get('enabled',True) is True
                provenance = config.get('marketplace')
                if isinstance(provenance, str) and SAFE_ID.fullmatch(provenance):
                    e['provenance']['marketplace'] = provenance
            _omit(e, 'plugin-config', 'Preserve native marketplace installation; no portability implied.')
            caps[ident] = e
    result = {'schemaVersion': 1, 'layer': 'global', 'capabilities': caps,
              'importPolicy': 'allowlist; no credential-store access; unknown values omitted; review source locally for unimported settings'}
    # Only the explicit model selector; never infer a subscription from stored tokens.
    model = data.get('model')
    provider_name = data.get('model_provider', 'native-codex')
    if isinstance(model, str) and SAFE_ID.fullmatch(model) and isinstance(provider_name, str) and SAFE_ID.fullmatch(provider_name):
        provider_id = 'provider.' + provider_name
        if provider_name == 'native-codex':
            caps[provider_id] = dict(_entry('provider', provider_id, source), auth='native-subscription',
                                     accountScope='global', portability='native-only', nativeHarness='codex')
            del caps[provider_id]['omissions']
        if provider_id in caps:
            model_id = 'model.' + model
            caps[model_id] = dict(_entry('model', model_id, source), provider=provider_id)
            del caps[model_id]['omissions']
            caps['route.imported-default'] = dict(_entry('route', 'Imported selection; traffic unverified', source), provider=provider_id, model=model_id)
            del caps['route.imported-default']['omissions']
            result['defaults'] = {'global': 'route.imported-default'}
    return result


def inventory(home=None):
    home = Path(home or Path.home())
    names = ('gh', 'aws', 'bw', 'wrangler', 'codex', 'claude', 'fx', 'paperclipai', 'node', 'npx', 'python3', 'skillq', 'hermes')
    caps = {}
    for name in names:
        executable = shutil.which(name)
        if executable:
            e = _entry('cli', name, 'PATH lookup; never executed')
            e.update(locator=executable)
            del e['omissions']
            caps['cli.' + name] = e
    skill_dir = home / '.codex/skills'
    links = list(skill_dir.iterdir()) if skill_dir.is_dir() else []
    report = {'brokenCodexSkillLinks': sum(p.is_symlink() and not p.exists() for p in links),
              'skillqDataPresent': (home / '.local/share/skill-directory').exists(),
              'skillqConfigPresent': (home / '.config/skill-directory/config.json').exists(),
              'canonicalSkillDirectoryPresent': (home / '.agents/skills').is_dir(),
              'paperclipSubscriptionWrapperPresent': (home / '.paperclip/instances/default/harness/codex-subscription').is_file()}
    return {'schemaVersion': 1, 'layer': 'global', 'capabilities': caps}, report
