"""Versioned, dependency-free, user-local Kibisis installation.

Only packaged program files are copied. Legacy skills, configs, approvals and
services remain in place. No shell profile edits, dependency installer, or
native cutover occurs implicitly.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

from . import __version__
from .core import RegistryError, canonical

PACKAGE = '@davidjbeveridge/kibisis'
REPOSITORY = 'git+https://github.com/davidjbeveridge/kibisis.git'
VERSION = re.compile(r'([0-9]+)\.([0-9]+)\.([0-9]+)')
RELEASE = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{64}')
MAX_FILE = 4 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024


def root():
    return Path.home().resolve() / '.local/share/kibisis'


def launcher():
    return Path.home().resolve() / '.local/bin/kib'


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _private(path):
    path = Path(path)
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise RegistryError('Kibisis state path must not traverse a symlink')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.stat()
    if not path.is_dir() or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise RegistryError('Kibisis state must be an owned private directory')
    return path


def _read(path, bound=MAX_FILE):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > bound:
            raise RegistryError('invalid or oversized program artifact')
        data = stream.read(bound + 1)
    if len(data) > bound or len(data) != info.st_size:
        raise RegistryError('program artifact changed while reading')
    return data


def _write(path, data, mode=0o600):
    with open(path,'xb',opener=lambda p,f: os.open(p,f,mode)) as stream:
        stream.write(data)
        os.fchmod(stream.fileno(),mode)
        stream.flush()
        os.fsync(stream.fileno())


def _fsync_dir(path):
    fd = os.open(path,os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def lock():
    directory = _private(root())
    fd = os.open(directory/'install.lock',os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RegistryError('invalid install lock')
        try:
            fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RegistryError('another Kibisis install or migration is active') from None
        yield directory
    finally:
        os.close(fd)


def _files(source):
    source = Path(source).resolve(strict=True)
    manifest = {}
    total = 0
    if not (source/'capreg').is_dir():
        raise RegistryError('complete Kibisis package required')
    candidates = [source/'package.json',source/'bin/kib']
    for path in (source/'capreg').rglob('*'):
        rel = path.relative_to(source)
        if any(part.startswith('.') or part == '__pycache__' for part in rel.parts):
            continue
        if path.is_symlink():
            raise RegistryError('linked program artifacts refused')
        if path.is_file() and (path.suffix in ('.py','.mjs','.swift','.md') or
                rel.as_posix() == 'capreg/schema.json' or
                rel.parts[:3] == ('capreg','skills','bin')):
            candidates.append(path)
    if len(candidates) > 2048:
        raise RegistryError('program file count exceeds bound')
    for path in sorted(set(candidates)):
        if path.resolve() != path:
            raise RegistryError('program artifact traverses a symlink')
        relative = path.relative_to(source).as_posix()
        raw = _read(path)
        total += len(raw)
        if total > MAX_TOTAL:
            raise RegistryError('program package exceeds size bound')
        mode = 0o755 if relative.startswith(('bin/','capreg/skills/bin/')) else 0o644
        manifest[relative] = (raw,mode)
    return manifest


def _manifest(files):
    return {name:{'sha256':_sha(data),'size':len(data),'mode':mode}
            for name,(data,mode) in sorted(files.items())}


def _package_version(files):
    pkg = json.loads(files['package.json'][0])
    version = pkg.get('version')
    if pkg.get('name') != PACKAGE or not isinstance(version,str) or not VERSION.fullmatch(version):
        raise RegistryError('unrecognized Kibisis package')
    match = re.search(rb'^__version__\s*=\s*["\']([^"\']+)["\']',
                      files['capreg/__init__.py'][0],re.M)
    if not match or match.group(1).decode() != version:
        raise RegistryError('Python and npm package versions disagree')
    return version


def _release(directory,ident):
    if not isinstance(ident,str) or not RELEASE.fullmatch(ident):
        raise RegistryError('invalid immutable release ID')
    path = directory/'releases'/ident
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise RegistryError('local release missing or not owned')
    files = _files(path)
    actual = _manifest(files)
    version = _package_version(files)
    expected = version+'-'+_sha(canonical(actual).encode())
    if ident != expected or json.loads(_read(path/'release.json')) != actual:
        raise RegistryError('installed release integrity mismatch')
    if any(stat.S_IMODE((path/name).stat().st_mode) != row['mode'] for name,row in actual.items()):
        raise RegistryError('installed release file modes changed')
    return path


def _pointer(directory,name):
    path = directory/name
    if not path.is_symlink():
        if path.exists():
            raise RegistryError('unexpected release pointer')
        return None
    value = os.readlink(path)
    if not value.startswith('releases/') or not RELEASE.fullmatch(value[len('releases/'):]):
        raise RegistryError('invalid release pointer')
    return value[len('releases/'):]


def _switch(directory,name,ident):
    if not RELEASE.fullmatch(ident):
        raise RegistryError('invalid release ID')
    temp = Path(tempfile.mkdtemp(prefix='.switch-',dir=directory))
    try:
        (temp/'pointer').symlink_to('releases/'+ident)
        os.replace(temp/'pointer',directory/name)
        _fsync_dir(directory)
    finally:
        shutil.rmtree(temp)


def _interpreter():
    return str(Path(sys.executable).resolve(strict=True))


def _shim(directory,python):
    # A stable absolute Python path avoids PATH-dependent behavior in GUI MCP clients.
    if any(c in python+str(directory) for c in '\n\r\x00'):
        raise RegistryError('invalid launcher path')
    return ('#!/bin/sh\n# Kibisis managed launcher v1\nexec '+shlex.quote(python)+
            ' -I -B '+shlex.quote(str(directory/'current/bin/kib'))+' "$@"\n').encode()


def _launcher_preflight(directory,python):
    path = launcher()
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise RegistryError('unrelated or symlinked kib launcher; preserve it and review')
    data = _shim(directory,python)
    if path.exists():
        existing = _read(path)
        if existing != data:
            # A genuine previous launcher can be repaired after Python itself
            # is upgraded. Match the exact known template, never just a marker.
            lines = existing.decode('utf-8').splitlines()
            if len(lines) != 3 or not lines[2].startswith('exec '):
                raise RegistryError('unrelated kib command already exists')
            args = shlex.split(lines[2][5:])
            if (len(args) != 5 or not Path(args[0]).is_absolute() or
                    existing != _shim(directory,args[0])):
                raise RegistryError('unrelated kib command already exists')
    return path,data


def _set_launcher(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists() and _read(path) == data and stat.S_IMODE(path.stat().st_mode) == 0o755:
        return
    fd,temp = tempfile.mkstemp(prefix='.kib-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data)
            os.fchmod(stream.fileno(),0o755)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp,path)
        _fsync_dir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _smoke(path,python,version):
    env = {'HOME':str(Path.home()),'PATH':os.defpath,'LANG':'C.UTF-8'}
    result = subprocess.run([python,'-I','-B',str(path/'bin/kib'),'--version'],
                            env=env,capture_output=True,text=True,timeout=30,check=True)
    if result.stdout.strip() != version:
        raise RegistryError('new Kibisis release failed version smoke')
    subprocess.run([python,'-I','-B',str(path/'bin/kib'),'--help'],
                   env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                   timeout=30,check=True)


def install(source):
    if sys.version_info < (3,11) or sys.platform not in ('darwin','linux'):
        raise RegistryError('Kibisis requires Python 3.11+ on macOS or Linux')
    files = _files(source)
    version = _package_version(files)
    manifest = _manifest(files)
    ident = version+'-'+_sha(canonical(manifest).encode())
    with lock() as directory:
        releases = _private(directory/'releases')
        previous = _pointer(directory,'current')
        python = _interpreter()
        path,shim = _launcher_preflight(directory,python)
        if previous:
            _release(directory,previous)
            if tuple(map(int,version.split('.'))) < tuple(map(int,previous.split('-',1)[0].split('.'))):
                raise RegistryError('downgrade refused; use explicit rollback')
        final = releases/ident
        if final.exists():
            _release(directory,ident)
        else:
            stage = Path(tempfile.mkdtemp(prefix='.stage-',dir=releases))
            try:
                for name,(raw,mode) in files.items():
                    target = stage/name
                    target.parent.mkdir(parents=True,exist_ok=True)
                    _write(target,raw,mode)
                _write(stage/'release.json',canonical(manifest).encode())
                _smoke(stage,python,version)
                stage.rename(final)
                _fsync_dir(releases)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
        _smoke(final,python,version)
        # Retain both releases, and switch only after the new code smoke check.
        # On interruption before activation the existing launcher stays usable.
        if previous != ident:
            if previous:
                _switch(directory,'previous',previous)
            _switch(directory,'current',ident)
        _set_launcher(path,shim)
    return {'version':version,'release':ident,'previous':previous,
            'launcher':str(path),'changed':previous!=ident,
            'nativeConfigurationChanged':False,'legacyDataMoved':False}


def rollback(ident=None):
    with lock() as directory:
        current = _pointer(directory,'current')
        selected = ident or _pointer(directory,'previous')
        if not current or not selected:
            raise RegistryError('no installed prior release to roll back to')
        path = _release(directory,selected)
        python = _interpreter()
        target,shim = _launcher_preflight(directory,python)
        _smoke(path,python,selected.split('-',1)[0])
        if current != selected:
            _switch(directory,'previous',current)
            _switch(directory,'current',selected)
        _set_launcher(target,shim)
    return {'release':selected,'previous':current,'changed':current!=selected,
            'nativeConfigurationChanged':False,'dataRollback':False}


def doctor():
    directory = root()
    current = _pointer(directory,'current')
    previous = _pointer(directory,'previous')
    verified = bool(current and _release(directory,current))
    home = Path.home()
    return {'product':'Kibisis','version':__version__,'current':current,
            'previous':previous,'releaseVerified':verified,
            'launcher':str(launcher()),'launcherExists':launcher().is_file(),
            'legacySkillqConfig':(home/'.config/skill-directory/config.json').is_file(),
            'legacySkillqReceipt':(home/'.local/state/skill-directory/installation.json').is_file(),
            'legacyRegistryState':(home/'.local/share/capability-registry').is_dir(),
            'legacyMigration':'run kib migrate to inspect remaining recognized bindings; legacy state is retained'}


def _version_tuple(version):
    if not isinstance(version,str) or not VERSION.fullmatch(version):
        raise RegistryError('expected a stable MAJOR.MINOR.PATCH release')
    parts=tuple(map(int,version.split('.')))
    if version != '.'.join(str(p) for p in parts):
        raise RegistryError('noncanonical version')
    return parts


def _npm_latest(npm, directory):
    # Resolve a stable dist-tag in an isolated cwd, not the caller's
    # project node_modules, package.json or project-specific .npmrc.
    # The user's normal authenticated npm configuration remains authoritative.
    result=subprocess.run([npm,'view',PACKAGE,'dist-tags.latest','--json'],
                          cwd=directory,capture_output=True,text=True,timeout=60,check=True)
    version=json.loads(result.stdout)
    _version_tuple(version)
    return version


def upgrade(source=None,ref=None,version=None,check=False):
    if sum(value is not None for value in (source,ref,version)) > 1:
        raise RegistryError('select only one upgrade source')
    if check and any(value is not None for value in (source,ref,version)):
        raise RegistryError('--check only checks the configured npm registry')
    if source:
        return install(source)
    npm=shutil.which('npm')
    if not npm:
        raise RegistryError('npm required to fetch a new release')
    active=doctor()['current']
    current=active.split('-',1)[0] if active else None
    with tempfile.TemporaryDirectory(prefix='kibisis-upgrade-') as directory:
        if ref:
            if not re.fullmatch(r'[a-f0-9]{40}',ref):
                raise RegistryError('pin an exact Git commit SHA')
            package=REPOSITORY+'#'+ref
        else:
            version=version or _npm_latest(npm,directory)
            desired=_version_tuple(version)
            comparison=_version_tuple(current) if current else None
            if check:
                return {'currentVersion':current,'latestVersion':version,
                        'updateAvailable':comparison is None or desired>comparison,
                        'changed':False}
            if comparison is not None and desired<comparison:
                raise RegistryError('downgrade refused; use explicit rollback')
            if comparison==desired:
                return {'currentVersion':current,'latestVersion':version,'changed':False,
                        'activeRelease':active}
            package=PACKAGE+'@'+version
        subprocess.run([npm,'exec','--ignore-scripts','--yes','--package='+package,'--','kibisis'],
                       cwd=directory,check=True,timeout=300)
    installed=doctor()['current']
    if not installed or (version is not None and installed.split('-',1)[0]!=version):
        raise RegistryError('upgrade did not activate the requested release')
    return {'requested':package,'activeRelease':installed,'changed':installed!=active}
