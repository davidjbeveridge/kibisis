"""Bounded host-local learning queue; optional offline Reach baseline.

A reviewed schedule never installs an OS job, reads sessions, runs an arbitrary
command, invokes paid inference, approves a proposal, or auto-promotes a skill.
SkillOpt/Sleep use their own separately reviewed execution and budget settings.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid

from .core import RegistryError, canonical
from .importers import checked_path
from .learning import prepare, _read, MAX_REPORT
from .managed import local_path
from .skill_package import _sha

MAX_SCHEDULE = 1024 * 1024
MAX_JOBS = 32
MAX_QUERIES = 100


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _path(value, directory=False):
    if not isinstance(value, str):
        raise RegistryError('absolute explicit local path required')
    path = checked_path(value)
    if (not path.is_absolute() or path.resolve(strict=True) != path or
            not (path.is_dir() if directory else path.is_file())):
        raise RegistryError('real absolute local path required')
    return path


def _pin(path, expected, limit=MAX_REPORT):
    path = _path(path)
    if not _digest(expected):
        raise RegistryError('review exact local artifact hash')
    raw = _read(path, limit)
    if _sha(raw) != expected:
        raise RegistryError('reviewed local artifact changed')
    return raw


def _schedule(path, expected):
    raw = _pin(str(path), expected, MAX_SCHEDULE)
    doc = json.loads(raw)
    if not isinstance(doc, dict) or set(doc) != {'schemaVersion', 'jobs'} or doc['schemaVersion'] != 1:
        raise RegistryError('invalid learning schedule')
    if not isinstance(doc['jobs'], list) or not 1 <= len(doc['jobs']) <= MAX_JOBS:
        raise RegistryError('schedule requires 1–32 explicit jobs')
    seen = set()
    for row in doc['jobs']:
        required = {'id', 'engine', 'skill', 'rivals', 'intervalSeconds'}
        optional = {'offlineReach'}
        if (not isinstance(row, dict) or not required <= set(row) <= required | optional or
                not isinstance(row['id'], str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', row['id']) or
                row['id'] in seen or row['engine'] not in ('reach','skillopt','skillopt-sleep') or
                type(row['intervalSeconds']) is not int or not 3600 <= row['intervalSeconds'] <= 31 * 86400 or
                not isinstance(row['rivals'], list) or len(row['rivals']) > 31):
            raise RegistryError('invalid or duplicate scheduled learning job')
        seen.add(row['id'])
        for path in [row['skill'], *row['rivals']]:
            if not isinstance(path, str) or not Path(path).is_absolute():
                raise RegistryError('explicit absolute skill paths required')
        if 'offlineReach' in row:
            cfg = row['offlineReach']
            if (row['engine'] != 'reach' or not isinstance(cfg, dict) or
                    set(cfg) != {'executable', 'executableSha256', 'queries', 'queriesSha256'} or
                    not all(isinstance(cfg[k], str) and Path(cfg[k]).is_absolute()
                            for k in ('executable', 'queries')) or
                    not _digest(cfg['executableSha256']) or not _digest(cfg['queriesSha256'])):
                raise RegistryError('offline Reach requires an explicit reviewed executable and queries')
    return doc


def _state_root(value):
    root = local_path(value)
    if ('.cache' not in root.parts or not root.is_dir() or
            root.stat().st_uid != os.getuid() or stat.S_IMODE(root.stat().st_mode) & 0o077):
        raise RegistryError('existing private 0700 learning queue under .cache required')
    return root


@contextmanager
def _lock(root):
    fd = os.open(root / 'queue.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RegistryError('invalid queue lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RegistryError('learning queue busy') from None
        yield
    finally:
        os.close(fd)


def _load_state(root):
    path = root / 'queue.json'
    if not path.exists():
        return None
    doc = json.loads(_read(path, MAX_REPORT))
    if (not isinstance(doc, dict) or set(doc) != {'schemaVersion', 'scheduleSha256', 'jobs'} or
            doc['schemaVersion'] != 1 or not _digest(doc['scheduleSha256']) or not isinstance(doc['jobs'], dict)):
        raise RegistryError('invalid local learning queue')
    return doc


def _save(root, doc):
    path = root / 'queue.json'
    if path.is_symlink():
        raise RegistryError('queue state symlink refused')
    fd, temporary = tempfile.mkstemp(prefix='.queue-', dir=root)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(canonical(doc).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _reach_offline(cfg, workspace, names):
    executable = _path(cfg['executable'])
    _pin(str(executable), cfg['executableSha256'])
    if not os.access(executable, os.X_OK) or executable.name != 'reach':
        raise RegistryError('reviewed Reach CLI executable required')
    query_bytes = _pin(cfg['queries'], cfg['queriesSha256'], MAX_SCHEDULE)
    query = json.loads(query_bytes)
    if (not isinstance(query, dict) or query.get('catalog_id') != 'all' or
            not isinstance(query.get('queries'), list) or not 1 <= len(query['queries']) <= MAX_QUERIES):
        raise RegistryError('bounded explicit Reach all-catalog query JSON required')
    for row in query['queries']:
        if not isinstance(row, dict) or row.get('expected_skill') not in [None, *names]:
            raise RegistryError('queries must target selected corpus or out-of-scope')
    query_file = workspace / 'reviewed-queries.json'
    with open(query_file, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(query_bytes)
    home = workspace / 'isolated-home'
    home.mkdir(mode=0o700)
    # Fixed offline driver and bounded explicit query set. This is not an OS
    # sandbox; the operator owns and reviews the actual installed Reach env.
    env = {'PATH': str(executable.parent) + ':/usr/bin:/bin',
           'HOME': str(home), 'XDG_CACHE_HOME': str(home / '.cache'),
           'LANG': 'C.UTF-8', 'PYTHONNOUSERSITE': '1'}
    result = workspace / 'baseline.jsonl'
    subprocess.run([str(executable), 'eval', '--skills', str(workspace / 'baseline/skills'),
                    '--queries', str(query_file), '--catalog', 'all', '--mode', 'all',
                    '--agent', 'keyword', '--attempts', '1', '--workers', '1',
                    '--yes', '--out', str(result)], cwd=home, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=180, check=True)
    report = result.with_name(result.name + '.artifact.json')
    raw = _read(report, MAX_REPORT)
    doc = json.loads(raw)
    if (doc.get('errors') != 0 or doc.get('provenance', {}).get('runtime') != 'keyword' or
            doc.get('scores', {}).get('scored', 0) <= 0):
        raise RegistryError('offline Reach report unavailable or incomplete')
    return {'report': str(report), 'reportSha256': _sha(raw),
            'queriesSha256': cfg['queriesSha256'], 'executableSha256': cfg['executableSha256'],
            'mode': 'keyword', 'modelCallsRequested': 0}


def tick(schedule, expected, state, max_jobs=1, now=None):
    """Create bounded due workspaces; keep unfinished jobs pending until closed."""
    if type(max_jobs) is not int or not 1 <= max_jobs <= 4:
        raise RegistryError('tick may start 1–4 jobs')
    if now is None:
        now = time.time()
    doc = _schedule(schedule, expected)
    root = _state_root(state)
    with _lock(root):
        current = _load_state(root) or {'schemaVersion': 1, 'scheduleSha256': expected, 'jobs': {}}
        if current['scheduleSha256'] != expected:
            raise RegistryError('schedule changed; use a new reviewed queue or finish the old schedule')
        # If a process died in preparation, preserve its files and stop automatic
        # retries for that job until an operator explicitly closes the failure.
        for record in current['jobs'].values():
            if record['status'] == 'preparing':
                record['status'] = 'failed'
                record['reason'] = 'interrupted-preparation'
        _save(root, current)
        started = []
        for row in doc['jobs']:
            ident = row['id']
            previous = current['jobs'].get(ident)
            if previous and (previous['status'] != 'closed' or now < previous['nextDue']):
                continue
            if len(started) >= max_jobs:
                break
            workspace_id = ident + '-' + uuid.uuid4().hex
            workspace = root / workspace_id
            record = {'id': ident, 'engine': row['engine'], 'workspaceId': workspace_id,
                      'workspace': str(workspace), 'status': 'preparing', 'startedAt': now,
                      'intervalSeconds': row['intervalSeconds']}
            current['jobs'][ident] = record
            _save(root, current)
            try:
                paths = [_path(row['skill'], directory=True),
                         *[_path(path, directory=True) for path in row['rivals']]]
                prepared = prepare(paths[0], paths[1:], workspace)
                record['workspaceSha256'] = prepared['workspaceSha256']
                record['status'] = 'queued'
                if 'offlineReach' in row:
                    record['offlineBaseline'] = _reach_offline(row['offlineReach'], workspace,
                                                               [path.name for path in paths])
            except (RegistryError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                record['status'] = 'failed'
                record['reason'] = 'preparation-or-offline-baseline-blocked'
            _save(root, current)
            started.append({'id': ident, 'workspaceId': workspace_id, 'status': record['status']})
        return {'started': started, 'queue': str(root / 'queue.json'),
                'autoPromotion': False, 'paidModelCallsRequested': 0}


def status(state):
    root = _state_root(state)
    with _lock(root):
        return _load_state(root) or {'initialized': False, 'jobs': {}}


def close(state, job, workspace_id, outcome, now=None):
    """Close one exact pending/failed job; preserve all workspaces and artifacts."""
    if outcome not in ('reviewed', 'rejected', 'cancelled', 'failed'):
        raise RegistryError('explicit learning outcome required')
    root = _state_root(state)
    with _lock(root):
        current = _load_state(root)
        record = current['jobs'].get(job) if current else None
        if not record or record['workspaceId'] != workspace_id or record['status'] not in ('queued', 'failed'):
            raise RegistryError('exact pending or failed workspace required')
        if record['status'] == 'failed' and outcome == 'reviewed':
            raise RegistryError('failed job cannot be marked reviewed')
        timestamp = time.time() if now is None else now
        record.update(status='closed', outcome=outcome, closedAt=timestamp,
                      nextDue=timestamp + record['intervalSeconds'])
        _save(root, current)
    return {'closed': True, 'id': job, 'workspaceId': workspace_id, 'nextDue': record['nextDue'],
            'activationGranted': False}
