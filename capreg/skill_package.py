"""Portable, explicitly reviewed skill packages, separate from metadata peers.

No automatic transfer, native registration, installation, execution or grants.
Packages may contain code or sensitive instructions: review before sharing.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile

from .core import RegistryError, canonical
from .importers import checked_path
from .managed import local_path
from .skills.skillq import metadata

MAX_FILES = 512
MAX_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE = 20 * 1024 * 1024
MAX_SKILL = 1024 * 1024
BLOCKED = {'.git', '.cache', 'node_modules', '.ssh', '.aws', 'credentials.json',
           'auth.json', 'tokens.json', '.netrc', '.npmrc', '.pypirc', '.ds_store'}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _parts(name):
    if not isinstance(name, str) or not name or len(name) > 512:
        raise RegistryError('unsafe package path')
    parts = name.split('/')
    for part in parts:
        folded = part.casefold()
        if (not part or part in ('.', '..') or len(part) > 180 or
                any(ord(c) < 32 or ord(c) == 127 or c in '\\:' for c in part) or
                part.endswith(('.', ' ')) or folded in BLOCKED or
                folded.startswith('.env') or folded.endswith(('.key', '.pem', '.p12', '.pfx'))):
            raise RegistryError('unsafe or credential-like package path')
    return parts


def _folder(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', value):
        raise RegistryError('skill folder needs a portable name')
    _parts(value)
    return value


def _mode(value):
    if (type(value) is not int or not 0 <= value <= 0o777 or
            not value & 0o400 or value & 0o022):
        raise RegistryError('unsafe skill file mode')
    return value


def _read_regular(path, max_bytes):
    # Never follow a resource link, even if replaced between enumeration/read.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
            raise RegistryError('nonregular or oversized package resource')
        data = stream.read(max_bytes + 1)
        after = os.fstat(stream.fileno())
        if (len(data) > max_bytes or len(data) != before.st_size or
                (before.st_size, before.st_mtime_ns, before.st_ctime_ns) !=
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
            raise RegistryError('resource changed while reading')
        return data, stat.S_IMODE(before.st_mode)


def _manifest(folder, files):
    _folder(folder)
    if not 1 <= len(files) <= MAX_FILES or 'SKILL.md' not in files:
        raise RegistryError('bounded package with SKILL.md required')
    paths = set()
    for name, (data, mode) in files.items():
        parts = _parts(name)
        _mode(mode)
        folded = '/'.join(p.casefold() for p in parts)
        if folded in paths:
            raise RegistryError('case-colliding package paths')
        paths.add(folded)
    for path in paths:
        if any('/'.join(path.split('/')[:i]) in paths for i in range(1, len(path.split('/')))):
            raise RegistryError('package file/directory collision')
    if sum(len(data) for data, _ in files.values()) > MAX_BYTES:
        raise RegistryError('package exceeds total size bound')
    raw = files['SKILL.md'][0]
    if len(raw) > MAX_SKILL:
        raise RegistryError('SKILL.md exceeds size bound')
    try:
        name = metadata(raw.decode('utf-8'))['name']
    except (UnicodeError, ValueError, KeyError):
        raise RegistryError('invalid Skillq frontmatter') from None
    return {'schemaVersion': 1, 'folder': folder, 'skillName': name,
            'files': {path: {'sha256': _sha(data), 'size': len(data), 'mode': mode}
                      for path, (data, mode) in sorted(files.items())}}


def _collect(source):
    files = {}
    total = 0
    for directory, dirs, names in os.walk(source, followlinks=False):
        for name in sorted(dirs):
            path = Path(directory) / name
            _parts(path.relative_to(source).as_posix())
            if path.is_symlink() or not path.is_dir():
                raise RegistryError('linked or nonregular package directory')
        for name in sorted(names):
            path = Path(directory) / name
            relative = path.relative_to(source).as_posix()
            _parts(relative)
            if path.is_symlink() or not path.resolve().is_relative_to(source):
                raise RegistryError('linked or external package file')
            if len(files) >= MAX_FILES:
                raise RegistryError('package exceeds file count bound')
            data, mode = _read_regular(path, MAX_BYTES - total)
            total += len(data)
            files[relative] = (data, _mode(mode))
    return _manifest(source.name, files), files


def _zip_write(archive, name, data):
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = zipfile.ZIP_STORED
    archive.writestr(info, data)


def export_package(source, out):
    """Capture one real skill folder into a new deterministic private archive."""
    original = checked_path(source)
    if original.is_symlink():
        raise RegistryError('select the real skill folder, not an alias')
    source = original.resolve(strict=True)
    if not source.is_dir():
        raise RegistryError('skill source directory required')
    out = local_path(out)
    if out.exists() or out.is_relative_to(source):
        raise RegistryError('new archive outside skill source required')
    manifest, files = _collect(source)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_STORED) as archive:
        _zip_write(archive, 'manifest.json', canonical(manifest).encode())
        for name, (data, _) in sorted(files.items()):
            _zip_write(archive, 'files/' + name, data)
    data = buffer.getvalue()
    if len(data) > MAX_ARCHIVE:
        raise RegistryError('package archive exceeds size bound')
    current, _ = _collect(source)
    if current != manifest:
        raise RegistryError('source changed during package capture')
    created = False
    try:
        with open(out, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
            created = True
            stream.write(data)
    except BaseException:
        if created:
            out.unlink(missing_ok=True)
        raise
    return {'archive': str(out), 'sha256': _sha(data), 'manifest': manifest,
            'transferred': False, 'activated': False, 'reviewRequired': True}


def _load(archive_path, expected=None):
    path = checked_path(archive_path)
    try:
        data, _ = _read_regular(path, MAX_ARCHIVE)
        sha = _sha(data)
        if expected is not None and (not isinstance(expected, str) or
                not re.fullmatch(r'[a-f0-9]{64}', expected) or sha != expected):
            raise RegistryError('package does not match reviewed archive hash')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if not 2 <= len(infos) <= MAX_FILES + 1:
                raise RegistryError('invalid package file count')
            names = [info.filename for info in infos]
            if len(set(names)) != len(names) or 'manifest.json' not in names:
                raise RegistryError('duplicate or missing package members')
            for info in infos:
                if (info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 1 or
                        info.is_dir() or stat.S_IFMT(info.external_attr >> 16) != stat.S_IFREG or
                        info.file_size > MAX_BYTES):
                    raise RegistryError('unsupported package member')
            if sum(info.file_size for info in infos) > MAX_ARCHIVE:
                raise RegistryError('oversized package members')
            manifest = json.loads(archive.read('manifest.json'))
            if (not isinstance(manifest, dict) or
                    set(manifest) != {'schemaVersion', 'folder', 'skillName', 'files'} or
                    type(manifest['schemaVersion']) is not int or manifest['schemaVersion'] != 1 or
                    not isinstance(manifest['files'], dict) or
                    not 1 <= len(manifest['files']) <= MAX_FILES):
                raise RegistryError('invalid package manifest')
            _folder(manifest['folder'])
            if set(names) != {'manifest.json', *('files/' + name for name in manifest['files'])}:
                raise RegistryError('archive members differ from manifest')
            files = {}
            for name, record in manifest['files'].items():
                _parts(name)
                if not isinstance(record, dict) or set(record) != {'sha256', 'size', 'mode'}:
                    raise RegistryError('invalid package file record')
                raw = archive.read('files/' + name)
                if (type(record['size']) is not int or len(raw) != record['size'] or
                        _sha(raw) != record['sha256']):
                    raise RegistryError('package resource hash/size mismatch')
                files[name] = (raw, _mode(record['mode']))
            if _manifest(manifest['folder'], files) != manifest:
                raise RegistryError('package manifest or frontmatter mismatch')
            return sha, manifest, files
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, RegistryError):
            raise
        raise RegistryError('package unavailable or invalid; raw details suppressed') from None


def inspect_package(archive):
    sha, manifest, _ = _load(archive)
    return {'sha256': sha, 'manifest': manifest, 'activated': False, 'reviewRequired': True}


def stage_package(archive, expected, out):
    """Validate all bytes before writing; stage only in Skillq-ignored cache."""
    out = local_path(out)
    # Skillq's event watcher registers arbitrary SKILL.md destinations.
    # Its .cache exclusion prevents review staging becoming an installation.
    if '.cache' not in out.parent.parts or out.exists() or out.is_symlink():
        raise RegistryError('new private review destination inside a .cache directory required')
    if not out.parent.is_dir():
        raise RegistryError('create the private review cache parent explicitly')
    sha, manifest, files = _load(archive, expected)
    out.mkdir(mode=0o700)
    try:
        target = out / manifest['folder']
        target.mkdir(mode=0o700)
        for name, (data, mode) in sorted(files.items()):
            path = target.joinpath(*_parts(name))
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(path, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                stream.write(data)
            path.chmod(mode)
        if _collect(target)[0] != manifest:
            raise RegistryError('staged package verification failed')
    except BaseException:
        shutil.rmtree(out)
        raise
    return {'archiveSha256': sha, 'stagedRoot': str(out), 'skill': manifest['folder'],
            'files': len(files), 'installed': False, 'activated': False}
