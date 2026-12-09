"""Single opt-in host-local scheduler surface for the future native app.

No listener, UI, arbitrary shell commands, inference, or automatic trust.
The existing Skillq filesystem watcher remains event-driven and independent.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess

from .core import RegistryError, canonical
from .managed import local_path
from .promotion import _pinned_json, _write_new
from .operations import atomic_json
from .skill_package import _sha
from .learning import _read, MAX_REPORT

LANES = {
    'projects': {'config','sha256','state'},
    'learning': {'schedule','sha256','state','maxJobs'},
    'releases': {'config','sha256','exchange','recovery','maxReleases'},
    'peer': {'settings','sha256'},
}


def _state(value):
    path = local_path(value)
    if not path.is_dir() or path.stat().st_uid != os.getuid() or stat.S_IMODE(path.stat().st_mode)&0o077:
        raise RegistryError('existing private daemon state directory required')
    return path


def _config(path,expected):
    doc = _pinned_json(path,expected)
    if (set(doc) != {'schemaVersion','lanes'} or doc['schemaVersion'] != 1 or
            not isinstance(doc['lanes'],dict) or not doc['lanes'] or
            not set(doc['lanes']) <= set(LANES)):
        raise RegistryError('invalid daemon configuration')
    for name,row in doc['lanes'].items():
        if not isinstance(row,dict) or set(row) != LANES[name]:
            raise RegistryError('invalid explicit daemon lane')
        for key,value in row.items():
            if key == 'sha256':
                if not isinstance(value,str) or not re.fullmatch(r'[a-f0-9]{64}',value):
                    raise RegistryError('exact reviewed child configuration hash required')
            elif key in ('maxJobs','maxReleases'):
                if type(value) is not int or not 1 <= value <= (4 if key == 'maxJobs' else 16):
                    raise RegistryError('daemon lane budget outside bounds')
            elif not isinstance(value,str) or not Path(value).is_absolute():
                raise RegistryError('explicit absolute local lane path required')
    return doc


@contextmanager
def _lock(state):
    fd = os.open(state/'daemon.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RegistryError('invalid daemon lock')
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RegistryError('daemon tick already active') from None
        yield
    finally:
        os.close(fd)


def _run(name,row):
    if name == 'projects':
        from .project_sync import sync_tick
        return sync_tick(row['config'],row['sha256'],row['state'])
    if name == 'learning':
        from .learning_queue import tick
        return tick(row['schedule'],row['sha256'],row['state'],row['maxJobs'])
    if name == 'releases':
        from .skill_release import sync_tick
        return sync_tick(row['config'],row['sha256'],row['exchange'],row['recovery'],row['maxReleases'])
    if name == 'peer':
        # This optional lane replaces, rather than duplicates, the older
        # peer scheduler. Existing reviewed SSH settings remain authoritative.
        raw = _read(row['settings'],MAX_REPORT)
        if _sha(raw) != row['sha256']:
            raise RegistryError('peer settings changed')
        from .sync import sync_once
        return sync_once(row['settings'])
    raise RegistryError('unknown daemon lane')


def tick(config,expected,state):
    doc = _config(config,expected)
    state = _state(state)
    with _lock(state):
        result = {'schemaVersion':1,'attemptedAt':datetime.now(timezone.utc).isoformat(),
                  'configSha256':expected,'lanes':{},'paidModelCallsRequested':0}
        for name in ('projects','learning','releases','peer'):
            if name not in doc['lanes']:
                continue
            try:
                detail = _run(name,doc['lanes'][name])
                result['lanes'][name] = {'status':'completed','result':detail}
            except (RegistryError,OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
                result['lanes'][name] = {'status':'blocked-review-required'}
        target = state/'daemon-status.json'
        if target.exists():
            atomic_json(target,result,_sha(_read(target,MAX_REPORT)))
        else:
            _write_new(target,canonical(result).encode())
    return result


def status(state):
    state = _state(state)
    target = state/'daemon-status.json'
    if not target.exists():
        return {'initialized':False}
    import json
    return json.loads(_read(target,MAX_REPORT))


def service_plan(config,expected,state,python,interval,out):
    _config(config,expected)
    state = _state(state)
    python = Path(python)
    if (not python.is_absolute() or not python.is_file() or not os.access(python,os.X_OK) or
            type(interval) is not int or not 60 <= interval <= 86400):
        raise RegistryError('installed Python interpreter and 60s–24h interval required')
    out = local_path(out)
    if not out.is_relative_to(state):
        raise RegistryError('write reviewed plist inside private daemon state')
    manifest = {'Label':'com.capreg.daemon','ProgramArguments':[str(python),'-m','capreg','daemon-tick',
               '--config-file',str(Path(config).resolve()),'--expected-sha256',expected,'--state',str(state)],
               'WorkingDirectory':str(state),'RunAtLoad':True,'StartInterval':interval,
               'StandardOutPath':str(state/'daemon.stdout.log'),
               'StandardErrorPath':str(state/'daemon.stderr.log'),
               'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'}}
    from .kib_install import launcher, root as kib_root
    stable = launcher()
    if stable.is_file() and (kib_root()/'current/capreg/daemon.py').resolve() == Path(__file__).resolve():
        manifest['ProgramArguments'] = [str(stable), *manifest['ProgramArguments'][3:]]
    raw = plistlib.dumps(manifest)
    _write_new(out,raw)
    return {'manifest':str(out),'sha256':_sha(raw),'installed':False,'serviceStarted':False}
