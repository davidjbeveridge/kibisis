"""Periodic read-only project discovery for a host-local daemon.

Review the source configuration once. Native inventories may change over time;
only additive workspace metadata is merged. Native registration is separate.
"""
from pathlib import Path

from .core import RegistryError
from .project_native import _codex, _list_codex, _opencode_list
from .projects import (_catalog_lock, _merge, _project_path, _read, _save_catalog,
                       _snapshot, parse_source, FORMATS)


def sync_tick(config_path, expected, state):
    config, digest = _read(config_path)
    if (digest != expected or not isinstance(config,dict) or
            set(config) != {'schemaVersion','sources'} or config['schemaVersion'] != 1 or
            not isinstance(config['sources'],list) or not 1 <= len(config['sources']) <= 16):
        raise RegistryError('review exact local project source configuration')
    state = _project_path(state)
    rows, counts = [], []
    # Capture all sources first. If any source is unavailable or invalid,
    # preserve the existing registry rather than treating failure as removal.
    for source in config['sources']:
        if not isinstance(source,dict):
            raise RegistryError('invalid project source configuration')
        kind = source.get('kind')
        if kind == 'file':
            if set(source) != {'kind','format','path'} or source['format'] not in FORMATS:
                raise RegistryError('invalid project file adapter configuration')
            path = Path(source['path'])
            if not path.is_absolute() or path.resolve() != path or path == state:
                raise RegistryError('explicit real native source file required')
            data, _ = _read(path)
            format = source['format']
        elif kind == 'codex':
            if set(source) != {'kind','executable','executableSha256','home'}:
                raise RegistryError('invalid Codex source configuration')
            with _codex(source['executable'],source['executableSha256'],source['home']) as call:
                data = _list_codex(call)
            format = 'codex-rpc'
        elif kind == 'opencode':
            if set(source) != {'kind','endpoint','version'}:
                raise RegistryError('invalid OpenCode source configuration')
            format = source['version']
            data = _opencode_list(source['endpoint'],format)
        else:
            raise RegistryError('unknown local project source')
        captured = parse_source(format,data)
        rows.extend(captured)
        counts.append({'format':format,'projects':len(captured)})
    with _catalog_lock(state):
        old, old_sha = _snapshot(state)
        proposed = _merge(old,rows)
        if proposed == old and old_sha is not None:
            return {'changed':False,'projects':len(old['projects']),
                    'sources':counts,'nativeChanged':False,'trustChanged':False}
        saved = _save_catalog(state,old_sha,proposed)
    return {'changed':True,'projects':len(proposed['projects']),'added':len(proposed['projects'])-len(old['projects']),
            'sha256':saved['sha256'],'sources':counts,'nativeChanged':False,'trustChanged':False}
