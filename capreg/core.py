"""Validation, deterministic overlays, discovery, route selection and previews."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re

KINDS = ('mcp', 'connector', 'skill', 'provider', 'model', 'route', 'harness', 'cli', 'plugin', 'mod')

class RegistryError(ValueError):
    pass

def canonical(value):
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n'

def _schema(value, schema, path='$'):
    """Validate the small JSON Schema vocabulary used by our bundled schema."""
    kinds = {'object': dict, 'array': list, 'string': str, 'boolean': bool, 'integer': int}
    if 'type' in schema and (not isinstance(value, kinds[schema['type']]) or
                             schema['type'] == 'integer' and isinstance(value, bool)):
        raise RegistryError(f'{path}: wrong type')
    if 'enum' in schema and value not in schema['enum']:
        raise RegistryError(f'{path}: unsupported value')
    if isinstance(value, str):
        if len(value) < schema.get('minLength', 0) or ('pattern' in schema and not re.fullmatch(schema['pattern'], value)):
            raise RegistryError(f'{path}: invalid string')
    if isinstance(value, dict):
        if any(k not in value for k in schema.get('required', [])):
            raise RegistryError(f'{path}: missing required field')
        for key, item in value.items():
            child = schema.get('properties', {}).get(key, schema.get('additionalProperties', {}))
            if child is False:
                raise RegistryError(f'{path}: unknown field')
            if isinstance(child, dict):
                _schema(item, child, f'{path}.{key}')
    if isinstance(value, list):
        for item in value:
            _schema(item, schema.get('items', {}), path + '[]')


def validate(doc, resolved=False):
    schema = json.loads(Path(__file__).with_name('schema.json').read_text())
    _schema(doc, schema)
    for ident, entry in doc.get('capabilities', {}).items():
        if entry.get('delete'):
            if resolved or doc['layer'] == 'global':
                raise RegistryError('tombstones only allowed in overlays')
            if entry != {'delete': True}:
                raise RegistryError('delete entries cannot carry fields')
            continue
        if entry.get('catalog'):
            from .composio_catalog import validate_entry
            validate_entry(ident, entry)
        if resolved or doc['layer'] == 'global':
            if not all(k in entry for k in ('kind', 'title', 'portability', 'provenance')):
                raise RegistryError(f'{ident}: incomplete capability')
            requirements = {'provider': ('auth', 'accountScope'), 'model': ('provider',), 'route': ('provider',)}
            if any(k not in entry for k in requirements.get(entry['kind'], ())):
                raise RegistryError('incomplete provider/model/route contract')
        if entry.get('kind') == 'plugin' and entry.get('portability') != 'native-only':
            raise RegistryError('marketplace plugins must remain native-only')
        if entry.get('kind') == 'mod' and entry.get('portability') != 'native-only':
            raise RegistryError('executable mods must remain native-only')
        api_harness = {'claude-mod':'claude', 'opencode-v1-plugin':'opencode',
                       'opencode-v2-plugin':'opencode', 'pi-extension':'pi', 'codex-plugin':'codex'}
        if entry.get('extensionApi') and (entry.get('kind') not in ('plugin','mod') or
                entry.get('nativeHarness') != api_harness[entry['extensionApi']]):
            raise RegistryError('extension API/harness mismatch')
        if entry.get('portability') == 'native-only' and not entry.get('nativeHarness'):
            raise RegistryError(f'{ident}: native-only needs nativeHarness')
        if 'setup' in entry:
            from .catalog import setup
            setup(entry['setup'])
        if 'command' in entry and not re.fullmatch(r'[~/A-Za-z0-9_.+-]+', entry['command']):
            raise RegistryError('command must be an explicit executable')
        for arg in entry.get('args', []) + [a for operation in entry.get('operations', {}).values() for a in operation['args']]:
            if re.search(r'(?i)(token|password|secret|api[-_]?key|authorization|bearer|[?=&])', arg):
                raise RegistryError('secret-bearing arguments must be external references')
        for field in ('endpoint', 'url'):
            if field in entry:
                from .importers import safe_url
                if safe_url(entry[field]) != entry[field]:
                    raise RegistryError(f'{ident}: unsafe endpoint')
    if resolved:
        caps = doc['capabilities']
        for ident, entry in caps.items():
            for field, expected in (('provider', 'provider'), ('model', 'model')):
                if field in entry and (entry[field] not in caps or caps[entry[field]]['kind'] != expected):
                    raise RegistryError(f'{ident}: dangling or wrong-kind {field}')
        for profile in doc.get('profiles', {}).values():
            if any(i not in caps for i in profile['expose']):
                raise RegistryError('profile references unknown capability')
        from .providers import validate_cliproxyapi
        credential_identities={}
        for ident,entry in caps.items():
            if entry['kind']!='provider':continue
            identity=(entry.get('accountScope'),entry.get('upstreamIdentity') or ident)
            for ref in entry.get('secretRefs',{}).values():
                if ref in credential_identities and credential_identities[ref]!=identity:
                    raise RegistryError('credential reference aliases distinct account/provider identities')
                credential_identities[ref]=identity
        endpoints = {}
        upstream_identities = {}
        frontend_refs = {}
        for entry in caps.values():
            if entry.get('adapter') == 'cliproxyapi':
                if entry['kind'] != 'provider':
                    raise RegistryError('provider adapter metadata belongs on providers only')
                validate_cliproxyapi(entry)
                endpoint = entry['endpoint'].rstrip('/')
                previous = endpoints.setdefault(endpoint, entry['accountScope'])
                identity_scope = upstream_identities.setdefault(entry['upstreamIdentity'], entry['accountScope'])
                ref_scope = frontend_refs.setdefault(entry['secretRefs']['apiKey'], entry['accountScope'])
                if identity_scope != entry['accountScope'] or ref_scope != entry['accountScope']:
                    raise RegistryError('CLIProxyAPI billing scopes require separate upstream identities and frontend key references')
                if previous != entry['accountScope']:
                    raise RegistryError('different CLIProxyAPI billing scopes require distinct dedicated endpoints; pooled fallback unverified')
        for scope, route in doc.get('defaults', {}).items():
            if route not in caps or caps[route]['kind'] != 'route':
                raise RegistryError('default references unknown route')
    return doc


def load(path):
    # JSON is the portable v1 format; YAML intentionally not needed at runtime.
    try:
        from .importers import checked_path
        return validate(json.loads(checked_path(path).read_text()))
    except (OSError, ValueError) as exc:
        # Parser errors can contain source text; never echo them.
        if isinstance(exc, RegistryError):
            raise
        raise RegistryError('cannot load valid registry JSON') from None


def merge(base, patch):
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return deepcopy(patch)
    result = deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and value == {'delete': True}:
            result.pop(key, None)
        else:
            result[key] = merge(result.get(key), value)
    return result


def resolve(documents):
    order = {'global': 0, 'project': 1, 'machine': 2, 'profile': 3}
    docs = list(documents)
    if not docs or docs[0]['layer'] != 'global':
        raise RegistryError('first layer must be global')
    if len({d['layer'] for d in docs}) != len(docs) or [order[d['layer']] for d in docs] != sorted(order[d['layer']] for d in docs):
        raise RegistryError('layers must be unique and ordered global, project, machine, profile')
    out = {}
    for doc in docs:
        validate(doc)
        for ident, entry in doc.get('capabilities', {}).items():
            old = out.get('capabilities', {}).get(ident, {})
            if old.get('portability') == 'native-only' and entry.get('portability', 'native-only') != 'native-only':
                raise RegistryError('overlays cannot make native capabilities portable')
        out = merge(out, doc)
    out['resolution']={'hasProjectLayer':any(d['layer']=='project' or d.get('resolution',{}).get('hasProjectLayer') for d in docs)}
    return validate(out, resolved=True)


def search(doc, query='', kind=None):
    return {k: v for k, v in sorted(doc['capabilities'].items())
            if (not kind or v['kind'] == kind) and query.lower() in
            (' '.join([k, v.get('title', ''), *v.get('tags', [])])).lower()}


def route(doc, project=None):
    """Select metadata only. Never fetch credentials or fall back across billing scopes."""
    defaults = doc.get('defaults', {})
    key = f'project:{project}' if project else 'global'
    if key not in defaults:
        raise RegistryError('no explicit route for requested billing scope')
    ident = defaults[key]
    selected = doc['capabilities'][ident]
    provider = doc['capabilities'][selected['provider']]
    if any(not c.get('enabled', True) for c in (selected, provider, doc['capabilities'].get(selected.get('model'), {}))):
        raise RegistryError('selected route, provider or model is disabled; no fallback')
    if provider.get('accountScope') != key:
        raise RegistryError('route account scope mismatch; no fallback')
    if selected.get('availability') == 'missing' or provider.get('availability') == 'missing' or (selected.get('model') and doc['capabilities'][selected['model']].get('availability') == 'missing'):
        raise RegistryError('route capability or model choice is missing')
    if provider.get('adapter') == 'cliproxyapi' and provider.get('upstreamBindingVerified') is not True:
        raise RegistryError('CLIProxyAPI upstream account binding is unverified; no pooled or personal fallback')
    if provider.get('omissions'):
        raise RegistryError('provider import needs review before routing')
    if project and provider.get('accountScope') != key:
        raise RegistryError('project route does not use project account identity')
    if provider.get('auth') == 'reference' and (not provider.get('secretRefs') or provider.get('credentialStatus') != 'configured'):
        raise RegistryError('project/provider credential reference is missing or unverified; no fallback')
    if provider.get('auth') == 'reference':
        for ref in provider.get('secretRefs', {}).values():
            if not ref.startswith('env:') or ref[4:] not in os.environ:
                raise RegistryError('credential reference unavailable; no fallback')
    if selected.get('model') and doc['capabilities'][selected['model']].get('provider') != selected['provider']:
        raise RegistryError('route model/provider identity mismatch')
    return {'route': ident, 'provider': selected['provider'], 'model': selected.get('model'),
            'mode': provider.get('auth', 'none'), 'verifiedTraffic': False}


def plan(doc, client, profile, project=None):
    if profile not in doc.get('profiles', {}):
        raise RegistryError('unknown exposure profile')
    selected = doc['profiles'][profile]
    if selected['harness'] != client:
        raise RegistryError('profile harness mismatch')
    result = {'schemaVersion': 1, 'client': client, 'profile': profile, 'previewOnly': True,
              'mcpServers': {}, 'native': [], 'omissions': [], 'skillq': [], 'route': None}
    for ident in sorted(selected['expose']):
        entry = doc['capabilities'][ident]
        reason = None
        if entry['kind'] in ('provider', 'model', 'route'):
            continue
        if not entry.get('enabled', True):
            reason = 'disabled'
        elif entry['portability'] == 'native-only':
            result['native'].append({'id': ident, 'harness': entry['nativeHarness'], 'provenance': entry['provenance']})
            reason = 'native-only: use owning harness; never portable configuration'
        elif entry.get('omissions'):
            reason = 'incomplete import: review omissions before enabling'
        elif entry.get('secretRefs') and any(not ref.startswith('env:') for ref in entry['secretRefs'].values()):
            reason = 'non-environment secret references need a future credential adapter'
        elif entry['kind'] == 'mcp':
            if entry.get('runtimeScope')=='host-local' or entry.get('url','').startswith('http://'):
                result['omissions'].append({'id':ident,'reason':'host-local HTTP requires reviewed registry activation; no direct native export'})
                continue
            cfg = {}
            for field in ('command', 'args', 'url'):
                if field in entry:
                    cfg[field] = entry[field]
            if 'command' not in cfg and 'url' not in cfg:
                reason = 'no executable connection metadata'
            elif entry.get('secretRefs'):
                if 'command' in cfg:
                    cfg['env_vars'] = sorted(entry['secretRefs'].values())
                    cfg['env_vars'] = [x[4:] for x in cfg['env_vars']]
                    if any(k != v[4:] for k, v in entry['secretRefs'].items()):
                        reason = 'environment rename requires explicit credential adapter'
                elif list(entry['secretRefs']) == ['bearer']:
                    cfg['bearer_token_env_var'] = entry['secretRefs']['bearer'][4:]
                else:
                    reason = 'header references require explicit credential adapter'
            if not reason:
                result['mcpServers'][ident] = cfg
        elif entry['kind'] == 'skill':
            result['skillq'].append({'id': ident, 'locator': entry.get('locator', ''), 'availability': entry.get('availability', 'unknown')})
        if reason:
            result['omissions'].append({'id': ident, 'reason': reason})
    from .inference_boundary import legacy_warnings
    result['warnings'] = legacy_warnings(doc)
    result['inferenceOwner'] = 'harness/operator'
    if client == 'paperclip':
        result['inferenceApplied'] = False
        result['instructions'] = 'Preserve the operator-owned Paperclip adapter and inference settings; review MCP integration separately.'
    return result


def codex_toml(preview):
    """Codex TOML fragment; literals encoded using JSON strings (valid TOML basic strings)."""
    lines = ['# REVIEW PREVIEW ONLY; do not replace an existing config.']
    for ident, cfg in sorted(preview['mcpServers'].items()):
        lines.append(f'[mcp_servers.{json.dumps(ident, ensure_ascii=False)}]')
        for key, value in sorted(cfg.items()):
            lines.append(f'{key} = {json.dumps(value, ensure_ascii=False)}')
        lines.append('')
    return '\n'.join(lines) + '\n'
