"""Native project API adapters; only allowlisted read/create operations.

Codex app-server projects are experimental and may differ from renderer
projects. No thread or trust state is written. OpenCode capture is a
read-only request to an explicitly selected local server.
"""
import contextlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time
from urllib.parse import urlencode, urlsplit

from .core import RegistryError
from .projects import (_key, _new, _project_path, _read, _roots, _snapshot, _root,
                       parse_source, MAX_PROJECTS, _text)
from .skill_package import _sha, _read_regular

MAX_RESPONSE = 8 * 1024 * 1024
MAX_CREATE = 32


def _codex_args(executable, expected, home):
    path = Path(executable)
    home = Path(home)
    if (not path.is_absolute() or path.resolve(strict=True) != path or
            not path.is_file() or not os.access(path, os.X_OK) or
            not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected)):
        raise RegistryError('reviewed absolute Codex executable and hash required')
    # Codex native binaries may exceed a normal skill-package file bound.
    import hashlib
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise RegistryError('Codex executable changed')
    if not home.is_absolute() or home.resolve(strict=True) != home or not home.is_dir():
        raise RegistryError('explicit real CODEX_HOME required')
    return path, home


@contextlib.contextmanager
def _codex(executable, expected, home):
    path, home = _codex_args(executable, expected, home)
    env = {'HOME': str(Path.home()), 'CODEX_HOME': str(home),
           'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8'}
    proc = subprocess.Popen([str(path), 'app-server', '--listen', 'stdio://'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env, cwd=home, bufsize=0)
    pending = b''
    sequence = 0
    deadline = time.monotonic() + 90
    def call(method, params):
        nonlocal pending, sequence
        if method not in ('initialize', 'project/list', 'project/create'):
            raise RegistryError('project adapter method not allowlisted')
        sequence += 1
        proc.stdin.write((json.dumps({'id': sequence, 'method': method, 'params': params})+'\n').encode())
        end = min(deadline, time.monotonic()+15)
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while time.monotonic() < end:
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    response = json.loads(line)
                    if 'method' in response and 'id' in response:
                        # No server-initiated approval requests are handled.
                        raise RegistryError('unexpected Codex server request')
                    if response.get('id') == sequence:
                        if 'error' in response or 'result' not in response:
                            raise RegistryError('Codex project RPC unavailable or rejected')
                        return response['result']
                if not selector.select(max(0, end-time.monotonic())):
                    break
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
                if len(pending) > MAX_RESPONSE:
                    raise RegistryError('Codex project RPC exceeded response bound')
        raise RegistryError('Codex project RPC timed out')
    try:
        call('initialize', {'clientInfo':{'name':'capreg-projects','version':'1.0'},
                            'capabilities':{'experimentalApi':True}})
        proc.stdin.write(b'{"method":"initialized"}\n')
        yield call
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def _list_codex(call):
    rows, seen, cursor = [], set(), None
    for _ in range(64):
        result = call('project/list', {'cursor':cursor,'limit':100})
        page = result['data']
        if not isinstance(page,list):
            raise RegistryError('invalid Codex project list')
        rows.extend(page)
        if len(rows) > MAX_PROJECTS:
            raise RegistryError('Codex project list exceeds bound')
        cursor = result.get('nextCursor')
        if cursor is None:
            # Allowlist name, roots and ID only. Drop all metadata and recency.
            return {'data':[{'id':p['id'],'name':p['name'],
                'roots':[{'path':r['path']} for r in p['roots']]} for p in rows],
                'nextCursor':None}
        if not isinstance(cursor,str) or not cursor or cursor in seen:
            raise RegistryError('invalid Codex pagination cursor')
        seen.add(cursor)
    raise RegistryError('Codex project pagination bound exceeded')


def capture_codex(executable, expected, home, out):
    with _codex(executable, expected, home) as call:
        data = _list_codex(call)
    rows = parse_source('codex-rpc', data)
    saved = _new(out, data)
    return {'snapshot':saved['path'],'sha256':saved['sha256'],'format':'codex-rpc',
            'projects':len(rows),'rootlessSkipped':len(data['data'])-len(rows),
            'nativeRegistrationVerified':False}


def _oc_get(endpoint, resource):
    url = urlsplit(endpoint)
    if (url.scheme != 'http' or url.hostname not in ('127.0.0.1','::1') or
            url.port is None or url.username or url.password or url.query or url.fragment or
            url.path not in ('','/')):
        raise RegistryError('explicit literal-loopback OpenCode HTTP origin required')
    if not (resource in ('/project','/api/project','/api/project?archived=true')
            or resource.startswith('/api/location?location%5Bdirectory%5D=')):
        raise RegistryError('OpenCode resource not allowlisted')
    conn = http.client.HTTPConnection(url.hostname,url.port,timeout=5)
    try:
        conn.request('GET',resource,headers={'Accept':'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise RegistryError('OpenCode project API unavailable or requires native authentication')
        raw = response.read(MAX_RESPONSE+1)
        if len(raw) > MAX_RESPONSE:
            raise RegistryError('OpenCode project response exceeds bound')
        return json.loads(raw)
    finally:
        conn.close()


def _opencode_list(endpoint, version):
    if version not in ('opencode-v1','opencode-v2'):
        raise RegistryError('explicit OpenCode API version required')
    data = _oc_get(endpoint,'/project' if version == 'opencode-v1' else '/api/project')
    rows = parse_source(version,data)
    field = 'worktree' if version == 'opencode-v1' else 'canonical'
    return [{'id':r['bindings']['opencode'],field:r['roots'][0],'name':r['name']}
            for r in rows]


def _oc_inventory(endpoint):
    data = _oc_get(endpoint,'/api/project?archived=true')
    if not isinstance(data,list) or len(data) > MAX_PROJECTS:
        raise RegistryError('invalid OpenCode project inventory')
    # A server can return both archived and current project records.
    rows = []
    for row in data:
        if row.get('id') == 'global':
            continue
        root = _root(row['canonical'])
        if not isinstance(row.get('time'),dict):
            raise RegistryError('OpenCode V2 project time metadata required')
        rows.append({'id':_text(row['id'],512),'root':root,
                     'archived':row['time'].get('archived') is not None})
    if len({r['id'] for r in rows}) != len(rows) or len({r['root'] for r in rows}) != len(rows):
        raise RegistryError('ambiguous native OpenCode project identity')
    return sorted(rows,key=lambda r:r['id'])


def _oc_projection(doc, inventory):
    by_root = {p['root']:p for p in inventory}
    actions, skipped = [], []
    for p in doc['projects']:
        if len(p['roots']) != 1:
            skipped.append({'id':p['id'],'reason':'multi-root-project'})
            continue
        root = p['roots'][0]
        existing = by_root.get(root)
        bound = p['bindings'].get('opencode')
        if existing:
            if bound and bound != existing['id']:
                raise RegistryError('OpenCode binding conflicts with native store')
            if existing['archived']:
                skipped.append({'id':p['id'],'reason':'native-project-archived'})
            continue
        if bound:
            skipped.append({'id':p['id'],'reason':'previous-native-binding-missing'})
            continue
        try:
            if _root(root,True) != root:
                raise RegistryError('project root changed')
        except RegistryError:
            skipped.append({'id':p['id'],'reason':'missing-or-changed-root'})
            continue
        folder = Path(root)
        # OpenCode can canonicalize nested folders and linked worktrees to a
        # different root. Do not use those to register new project identities.
        if ((folder/'.git').is_file() or
                (not (folder/'.git').is_dir() and not (folder/'.hg').is_dir()
                 and any((p/'.git').exists() or (p/'.hg').exists() for p in folder.parents))):
            skipped.append({'id':p['id'],'reason':'nested-or-linked-worktree'})
            continue
        actions.append({'id':p['id'],'root':root})
    if len(actions) > MAX_CREATE:
        raise RegistryError('review at most 32 missing OpenCode projects per pass')
    return actions, skipped


def opencode_plan(state, endpoint, out):
    doc,state_sha = _snapshot(state)
    if state_sha is None:
        raise RegistryError('adopt shared project catalog first')
    inventory = _oc_inventory(endpoint)
    actions,skipped = _oc_projection(doc,inventory)
    plan = {'schemaVersion':1,'state':str(_project_path(state)),'stateSha256':state_sha,
            'endpoint':endpoint,'nativeBefore':inventory,'register':actions,'skipped':skipped}
    saved = _new(out,plan)
    return {'plan':saved['path'],'sha256':saved['sha256'],'register':len(actions),
            'skipped':skipped,'nativeChanged':False,
            'mayLoadNativeProjectConfiguration':True}


def opencode_apply(plan_file, expected, out):
    plan,digest = _read(plan_file)
    if digest != expected or plan.get('schemaVersion') != 1:
        raise RegistryError('review exact OpenCode registration plan')
    doc,state_sha = _snapshot(plan['state'])
    if state_sha != plan['stateSha256']:
        raise RegistryError('shared project catalog changed')
    out = _project_path(out)
    if out.exists():
        raise RegistryError('new result snapshot required')
    endpoint = plan['endpoint']
    inventory = _oc_inventory(endpoint)
    actions,skipped = _oc_projection(doc,inventory)
    if inventory != plan['nativeBefore'] or actions != plan['register'] or skipped != plan['skipped']:
        raise RegistryError('native OpenCode project list changed; regenerate plan')
    registered = []
    for action in actions:
        root = action['root']
        # This native endpoint resolves and persists a location and may load
        # the project's normal config/plugins. It is never called by capture
        # or a periodic discovery tick. Explicit plan approval is required.
        inventory = _oc_inventory(endpoint)
        existing = [r for r in inventory if r['root'] == root]
        if existing:
            if existing[0]['archived']:
                raise RegistryError('project archived during registration; stop')
            continue
        if _root(root,True) != root:
            raise RegistryError('project root changed')
        result = _oc_get(endpoint,'/api/location?' + urlencode({'location[directory]':root}))
        project = result['project']
        if _root(project['canonical'],True) != root:
            raise RegistryError('OpenCode resolved a different canonical project; capture current list')
        registered.append(project['id'])
    data = _opencode_list(endpoint,'opencode-v2')
    present = {r['canonical'] for r in data}
    if any(a['root'] not in present for a in actions):
        raise RegistryError('native registration not verified; capture current list')
    saved = _new(out,data)
    return {'registered':len(registered),'snapshot':saved['path'],'sha256':saved['sha256'],
            'format':'opencode-v2','nativeAPIInventoryVerified':True,
            'desktopSidebarVerified':False,'trustChanged':False,'sessionsCreatedByAdapter':False}


def capture_opencode(endpoint, version, out):
    data = _opencode_list(endpoint,version)
    saved = _new(out,data)
    return {'snapshot':saved['path'],'sha256':saved['sha256'],'format':version,'projects':len(data)}


def _codex_projection(doc, data):
    native = parse_source('codex-rpc',data)
    by_roots = {}
    ids = set()
    for p in native:
        key = _key(p['roots'])
        ident = p['bindings']['codex']
        if key in by_roots or ident in ids:
            raise RegistryError('ambiguous native project identity; resolve before registration')
        by_roots[key] = p
        ids.add(ident)
    actions, skipped = [], []
    for p in doc['projects']:
        key = _key(p['roots'])
        existing = by_roots.get(key)
        bound = p['bindings'].get('codex')
        if existing:
            if bound is not None and bound != existing['bindings']['codex']:
                raise RegistryError('previous Codex binding conflicts with current store')
            continue
        if bound:
            # A disappearing bound project may have been removed intentionally.
            skipped.append({'id':p['id'],'reason':'previous-native-binding-missing'})
            continue
        try:
            if _roots(p['roots'],True) != p['roots']:
                raise RegistryError('project moved')
        except RegistryError:
            skipped.append({'id':p['id'],'reason':'missing-or-changed-root'})
            continue
        actions.append({'id':p['id'],'name':p['name'],'roots':p['roots']})
    if len(actions) > MAX_CREATE:
        raise RegistryError('review at most 32 missing native projects per registration pass')
    return actions, skipped


def codex_plan(state, executable, expected, home, out):
    doc, state_sha = _snapshot(state)
    if state_sha is None:
        raise RegistryError('adopt shared project catalog first')
    with _codex(executable,expected,home) as call:
        snapshot = _list_codex(call)
    actions, skipped = _codex_projection(doc,snapshot)
    plan = {'schemaVersion':1,'state':str(_project_path(state)),'stateSha256':state_sha,
            'executable':str(executable),'executableSha256':expected,'home':str(home),
            'nativeBefore':snapshot,'create':actions,'skipped':skipped}
    saved = _new(out,plan)
    return {'plan':saved['path'],'sha256':saved['sha256'],'create':len(actions),
            'skipped':skipped,'nativeChanged':False}


def codex_apply(plan_file, expected, out):
    plan, digest = _read(plan_file)
    if expected != digest or plan.get('schemaVersion') != 1:
        raise RegistryError('review exact native project registration plan')
    doc, state_sha = _snapshot(plan['state'])
    if state_sha != plan['stateSha256']:
        raise RegistryError('shared project catalog changed')
    out = _project_path(out)
    if out.exists():
        raise RegistryError('new result snapshot required')
    with _codex(plan['executable'],plan['executableSha256'],plan['home']) as call:
        current = _list_codex(call)
        actions, skipped = _codex_projection(doc,current)
        if current != plan['nativeBefore'] or actions != plan['create'] or skipped != plan['skipped']:
            raise RegistryError('native project list changed; regenerate reviewed plan')
        created = []
        for row in actions:
            # Re-read before each create; never overwrite or delete a native project.
            current = _list_codex(call)
            matches = [p for p in parse_source('codex-rpc',current) if _key(p['roots']) == _key(row['roots'])]
            if len(matches) > 1:
                raise RegistryError('ambiguous native project root')
            if not matches:
                result = call('project/create', {'name':row['name'],
                    'roots':[{'path':r} for r in row['roots']],
                    'idempotencyKey':'capreg:' + row['id']})
                p = result['project']
                if _key(_roots([r['path'] for r in p['roots']],True)) != _key(row['roots']):
                    raise RegistryError('native project creation returned different roots')
                created.append(p['id'])
        data = _list_codex(call)
        known = {_key(p['roots']) for p in parse_source('codex-rpc',data)}
        if any(_key(p['roots']) not in known for p in actions):
            raise RegistryError('native project creation not verified; capture current list')
    saved = _new(out,data)
    return {'created':len(created),'snapshot':saved['path'],'sha256':saved['sha256'],
            'format':'codex-rpc','appServerVerified':True,'desktopSidebarVerified':False,
            'trustChanged':False,'sessionsMoved':False}
