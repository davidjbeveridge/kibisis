"""Machine-local project catalog. Native state is imported, never cloned.

A project is a named, ordered set of local roots with optional harness-native
IDs. Exact root sets match across harnesses. Trust, permissions, conversations,
commands, worktree provisioning, account bindings and secrets are not copied.
"""
import hashlib
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import unicodedata
from urllib.parse import urlencode

from .core import RegistryError, canonical
from .importers import checked_path
from .managed import local_path
from .operations import atomic_json
from .skill_package import _read_regular, _sha

MAX_INPUT = 16 * 1024 * 1024
MAX_PROJECTS = 4096
HARNESS = ('codex', 'codex-desktop', 'opencode', 'opencode-desktop',
           'claude', 'agy', 'pi', 'fx', 'gemini', 'cursor')
FORMATS = ('codex-rpc', 'codex-desktop-legacy', 'opencode-v1', 'opencode-v2',
           'claude-local', 'explicit')
ADAPTER_HARNESS = {'codex-rpc':'codex', 'codex-desktop-legacy':'codex-desktop',
                   'opencode-v1':'opencode', 'opencode-v2':'opencode',
                   'claude-local':'claude'}


def _text(value, bound=256):
    if (not isinstance(value, str) or not value.strip() or len(value) > bound or
            any(unicodedata.category(c) in ('Cc','Cf') for c in value)):
        raise RegistryError('invalid project label or identifier')
    return value


def _root(value, must_exist=False):
    value = _text(value, 4096)
    path = Path(value)
    if (not path.is_absolute() or value.startswith('//') or '..' in path.parts or
            path == Path('/') or path == Path('/net') or path.is_relative_to('/net')):
        raise RegistryError('explicit local absolute project directory required')
    try:
        path = path.resolve(strict=must_exist)
    except (OSError, RuntimeError):
        raise RegistryError('project directory unavailable') from None
    if path == Path('/') or path == Path('/net') or path.is_relative_to('/net'):
        raise RegistryError('system root or network share is not a project')
    if must_exist and not path.is_dir():
        raise RegistryError('project directory unavailable')
    return str(path)


def _roots(values, must_exist=False):
    if not isinstance(values, list) or not 1 <= len(values) <= 32:
        raise RegistryError('project requires 1–32 roots')
    roots = list(dict.fromkeys(_root(x, must_exist) for x in values))
    return roots


def _key(roots):
    return tuple(sorted(roots))


def _id(roots):
    return 'project-' + hashlib.sha256(canonical(sorted(roots)).encode()).hexdigest()[:24]


def _row(name, roots, harness=None, native_id=None):
    roots = _roots(roots)
    name = _text(name or Path(roots[0]).name)
    binding = {}
    if harness is not None:
        if harness not in HARNESS:
            raise RegistryError('unknown harness')
        binding[harness] = _text(native_id, 512)
    return {'id': _id(roots), 'name': name, 'roots': roots, 'bindings': binding}


def _read(path):
    path = checked_path(path)
    raw, _ = _read_regular(path, MAX_INPUT)
    return json.loads(raw), _sha(raw)


def _project_path(path):
    path = local_path(path)
    if not path.parent.is_dir():
        raise RegistryError('create the private project state directory first')
    # Keep local machine inventory outside native configuration and Git.
    if stat.S_IMODE(path.parent.stat().st_mode) & 0o077:
        raise RegistryError('project state parent must be private (0700)')
    return path


def _new(path, doc):
    path = _project_path(path)
    raw = canonical(doc).encode()
    with open(path, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(raw)
    return {'path': str(path), 'sha256': _sha(raw)}


def _validate(doc):
    if (not isinstance(doc, dict) or set(doc) != {'schemaVersion','projects'} or
            doc['schemaVersion'] != 1 or not isinstance(doc['projects'], list) or
            len(doc['projects']) > MAX_PROJECTS):
        raise RegistryError('invalid local project catalog')
    ids, bindings = set(), set()
    for row in doc['projects']:
        if (not isinstance(row, dict) or set(row) != {'id','name','roots','bindings'} or
                not isinstance(row['bindings'], dict) or not set(row['bindings']) <= set(HARNESS)):
            raise RegistryError('invalid project record')
        roots = _roots(row['roots'])
        if roots != row['roots'] or row['id'] != _id(roots) or row['id'] in ids:
            raise RegistryError('duplicate or changed project identity')
        _text(row['name'])
        ids.add(row['id'])
        for harness, ident in row['bindings'].items():
            key = (harness, _text(ident, 512))
            if key in bindings:
                raise RegistryError('native project ID bound to multiple root sets')
            bindings.add(key)
    return doc


def _snapshot(state):
    state = _project_path(state)
    if not state.exists():
        return {'schemaVersion':1,'projects':[]}, None
    doc, digest = _read(state)
    return _validate(doc), digest


def parse_source(format, data):
    """Project metadata only. Never emit arbitrary native configuration."""
    rows = []
    if format == 'codex-rpc':
        # Source: Codex app-server v2 ProjectListResponse, all pages collected.
        if not isinstance(data, dict) or data.get('nextCursor') not in (None, '') or not isinstance(data.get('data'), list):
            raise RegistryError('complete Codex project/list result required')
        for p in data['data']:
            # Rootless native projects have no local workspace equivalent.
            if p['roots']:
                rows.append(_row(p['name'], [r['path'] for r in p['roots']], 'codex', p['id']))
    elif format == 'codex-desktop-legacy':
        # Old desktop format only. Current account-scoped local-projects
        # is not reverse engineered or rewritten; use the app-server API.
        if not isinstance(data, dict) or 'local-projects' in data:
            raise RegistryError('new Codex project state requires native project/list snapshot')
        paths = data.get('electron-saved-workspace-roots')
        labels = data.get('electron-workspace-root-labels', {})
        if not isinstance(paths, list) or not isinstance(labels, dict):
            raise RegistryError('legacy Codex project roots unavailable')
        for path in paths:
            rows.append(_row(labels.get(path), [path], 'codex-desktop', path))
    elif format in ('opencode-v1','opencode-v2'):
        field = 'worktree' if format == 'opencode-v1' else 'canonical'
        if not isinstance(data, list):
            raise RegistryError('OpenCode project list array required')
        for p in data:
            if p.get('id') == 'global' or p.get('time', {}).get('archived') is not None:
                continue
            rows.append(_row(p.get('name'), [p[field]], 'opencode', p['id']))
    elif format == 'claude-local':
        if not isinstance(data, dict) or not isinstance(data.get('projects'), dict):
            raise RegistryError('Claude local projects mapping required')
        for path in data['projects']:
            # Only the path keys. The values may contain private trust/MCP state.
            rows.append(_row(None, [path], 'claude', path))
    elif format == 'explicit':
        if not isinstance(data, dict) or set(data) != {'projects'} or not isinstance(data['projects'], list):
            raise RegistryError('explicit project export required')
        for p in data['projects']:
            if not isinstance(p, dict) or not {'name','roots'} <= set(p) <= {'name','roots','harness','nativeId'}:
                raise RegistryError('invalid explicit project record')
            if ('harness' in p) != ('nativeId' in p):
                raise RegistryError('harness and native ID must be provided together')
            rows.append(_row(p['name'], p['roots'], p.get('harness'), p.get('nativeId')))
    else:
        raise RegistryError('unsupported project source format')
    if len(rows) > MAX_PROJECTS:
        raise RegistryError('too many project rows')
    return rows


def _merge(doc, rows):
    # Union is deliberately additive. Source deletion, names, and changed
    # native IDs require a separate explicit decision, not last-write-wins.
    result = json.loads(canonical(doc))
    index = {_key(p['roots']): p for p in result['projects']}
    for row in rows:
        key = _key(row['roots'])
        if key not in index:
            result['projects'].append(row)
            index[key] = row
            continue
        existing = index[key]
        for harness, ident in row['bindings'].items():
            previous = existing['bindings'].get(harness)
            if previous is not None and previous != ident:
                raise RegistryError('conflicting native project IDs for same roots')
            existing['bindings'][harness] = ident
    return _validate(result)


def import_plan(state, sources, out):
    """sources = [(format, absolute path), ...]; snapshot and review before write."""
    state = _project_path(state)
    if not 1 <= len(sources) <= 32:
        raise RegistryError('explicit project sources required')
    old, old_sha = _snapshot(state)
    records, rows = [], []
    for format, path in sources:
        path = checked_path(path)
        if not path.is_absolute() or path.resolve() != path:
            raise RegistryError('absolute real native snapshot path required')
        data, digest = _read(path)
        rows.extend(parse_source(format, data))
        records.append({'format': format, 'path': str(path), 'sha256': digest})
    proposed = _merge(old, rows)
    plan = {'schemaVersion':1,'state':str(state),'beforeSha256':old_sha,
            'sources':records,'after':proposed}
    result = _new(out, plan)
    return {'plan':result['path'],'sha256':result['sha256'],
            'existing':len(old['projects']),'projects':len(proposed['projects']),
            'missingRoots':sum(not Path(root).is_dir() for p in proposed['projects'] for root in p['roots']),
            'nativeChanged':False}


@contextmanager
def _catalog_lock(state):
    state = _project_path(state)
    path = state.with_name(state.name + '.lock')
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RegistryError('invalid local project lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RegistryError('local project catalog busy; retry') from None
        yield
    finally:
        os.close(fd)


def _save_catalog(state, old_sha, proposed):
    if old_sha is None:
        return _new(state, proposed)
    return atomic_json(state, proposed, old_sha)


def apply_import(plan_path, expected):
    plan, digest = _read(plan_path)
    if digest != expected or plan.get('schemaVersion') != 1:
        raise RegistryError('review exact project import plan')
    state = _project_path(plan['state'])
    with _catalog_lock(state):
        old, old_sha = _snapshot(state)
        if old_sha != plan['beforeSha256']:
            raise RegistryError('project catalog changed after review')
        rows = []
        for source in plan['sources']:
            data, digest = _read(source['path'])
            if digest != source['sha256']:
                raise RegistryError('native source changed after review')
            rows.extend(parse_source(source['format'], data))
        proposed = _merge(old, rows)
        if proposed != plan['after']:
            raise RegistryError('project import plan no longer matches source')
        saved = _save_catalog(state, old_sha, proposed)
    return {'projects':len(proposed['projects']),'sha256':saved['sha256'],
            'nativeChanged':False,'trustChanged':False}


def list_projects(state):
    doc, digest = _snapshot(state)
    return {'schemaVersion':1,'projects':[
        {**row,'available':all(Path(root).is_dir() for root in row['roots'])}
        for row in doc['projects']], 'sha256':digest}


def _select(state, selector):
    doc, _ = _snapshot(state)
    found = [p for p in doc['projects'] if selector in (p['id'],p['name'])]
    if len(found) != 1:
        raise RegistryError('select one exact project ID or unique name')
    row = found[0]
    if _roots(row['roots'], must_exist=True) != row['roots']:
        raise RegistryError('project roots moved; review a new import')
    return row


def launch_plan(state, selector, harness):
    row = _select(state, selector)
    roots, bindings = row['roots'], row['bindings']
    cwd = roots[0]
    extra = roots[1:]
    if harness == 'codex':
        argv = ['codex', '-C', cwd]
        for path in extra:
            argv += ['--add-dir', path]
    elif harness == 'claude':
        argv = ['claude']
        for path in extra:
            argv += ['--add-dir', path]
    elif harness == 'agy':
        if 'agy' in bindings:
            argv = ['agy', '--project=' + bindings['agy']]
        elif extra:
            raise RegistryError('create/bind a native multi-folder Antigravity project first')
        else:
            # Creating a new project is an explicit launch action only.
            argv = ['agy', '--new-project']
    elif harness in ('opencode','pi','fx','gemini'):
        if extra:
            raise RegistryError('this adapter cannot represent multiple project roots')
        argv = ['opencode', cwd] if harness == 'opencode' else [harness]
    elif harness == 'codex-desktop':
        if extra:
            raise RegistryError('use a native multi-folder Codex project binding')
        argv = ['codex', 'app', cwd]
    elif harness == 'opencode-desktop':
        if extra:
            raise RegistryError('OpenCode desktop needs one project location')
        argv = ['open', 'opencode://open-project?' + urlencode({'directory':cwd})]
    elif harness == 'cursor':
        if extra:
            raise RegistryError('multi-root Cursor workspace must be configured separately')
        argv = ['cursor', cwd]
    else:
        raise RegistryError('unknown launch adapter')
    return {'project':row['id'],'name':row['name'],'harness':harness,
            'cwd':cwd,'roots':roots,'argv':argv,
            'requiresNativeConfirmation':harness in ('agy','opencode-desktop','codex-desktop'),
            'trustChanged':False,'nativeRegistrationVerified':False}


def launch(state, selector, harness, execute=False):
    plan = launch_plan(state, selector, harness)
    if execute:
        # This is an explicit interactive user CLI action, never daemon/MCP.
        if harness == 'opencode-desktop' and os.sys.platform != 'darwin':
            raise RegistryError('desktop deep-link launch currently supported on macOS')
        import shutil
        executable = shutil.which(plan['argv'][0])
        if not executable:
            raise RegistryError('selected harness not installed')
        completed = subprocess.run([executable,*plan['argv'][1:]], cwd=plan['cwd'], check=False)
        return {**plan,'executed':True,'exitCode':completed.returncode}
    return plan


def projection(state, harness):
    """Plan missing registrations; never add trust or create native sessions."""
    doc, _ = _snapshot(state)
    if harness not in HARNESS:
        raise RegistryError('unknown harness')
    result = []
    for p in doc['projects']:
        if not all(Path(r).is_dir() for r in p['roots']):
            result.append({'id':p['id'],'status':'missing-root'})
            continue
        if harness in p['bindings']:
            result.append({'id':p['id'],'status':'bound','nativeId':p['bindings'][harness]})
            continue
        try:
            result.append({'id':p['id'],'status':'needs-native-registration',
                           'launch':launch_plan(state,p['id'],harness)})
        except RegistryError:
            result.append({'id':p['id'],'status':'manual-multi-root-setup'})
    return {'harness':harness,'projects':result,'nativeChanged':False}


def add_project(state, name, roots):
    """Explicit local catalog edit; never creates directories or native projects."""
    state = _project_path(state)
    row = _row(name, _roots(roots, True))
    with _catalog_lock(state):
        old, old_sha = _snapshot(state)
        proposed = _merge(old, [row])
        if proposed == old:
            return {'id':row['id'],'changed':False,'nativeChanged':False}
        saved = _save_catalog(state, old_sha, proposed)
    return {'id':row['id'],'changed':True,'sha256':saved['sha256'],'nativeChanged':False}
