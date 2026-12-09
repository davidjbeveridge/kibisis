"""Publish and apply exact reviewed skill releases through a private sync folder.

The exchange transport is operator-owned (e.g. Syncthing or an existing SSH
transfer). Release metadata carries no local roots, native bindings or grants.
An incoming release is not approval; deployment requires a pinned local plan
or a reviewed subscription pin. Only existing standalone SKILL.md updates
are supported here. General new skill installation remains separate.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from .core import RegistryError, canonical
from .managed import local_path
from .operations import atomic_json
from .promotion import (_pinned_json, _target, _replace, _write_new, _fsync_dir,
                        _sha_format)
from .skill_package import _collect, _load, _sha, export_package, MAX_SKILL
from .learning import _read, MAX_REPORT
from .skills import skillq as engine


def _private_directory(path):
    path = local_path(path)
    if (not path.is_dir() or path.stat().st_uid != os.getuid() or
            stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise RegistryError('existing private operator-owned release directory required')
    return path


def _validate_release(doc):
    if (not isinstance(doc,dict) or set(doc) != {'schemaVersion','before','after','packageSha256'} or
            doc['schemaVersion'] != 1 or not _sha_format(doc['packageSha256'])):
        raise RegistryError('invalid release manifest')
    before,after = doc['before'],doc['after']
    if (before['folder'] != after['folder'] or before['skillName'] != after['skillName'] or
            before['schemaVersion'] != 1 or after['schemaVersion'] != 1 or
            {k:v for k,v in before['files'].items() if k != 'SKILL.md'} !=
            {k:v for k,v in after['files'].items() if k != 'SKILL.md'} or
            before['files']['SKILL.md']['mode'] != after['files']['SKILL.md']['mode'] or
            before['files']['SKILL.md']['sha256'] == after['files']['SKILL.md']['sha256']):
        raise RegistryError('release must be one identity-preserving document update')
    for entry in (before['files']['SKILL.md'],after['files']['SKILL.md']):
        if (not _sha_format(entry['sha256']) or type(entry['size']) is not int or
                not 0 <= entry['size'] <= MAX_SKILL):
            raise RegistryError('invalid release document record')
    return doc


def publish(receipt_dir, expected, exchange):
    receipt_dir = local_path(receipt_dir)
    if '.cache' not in receipt_dir.parent.parts:
        raise RegistryError('local promotion receipt required')
    receipt = _pinned_json(receipt_dir/'receipt.json',expected)
    if receipt.get('schemaVersion') != 1 or receipt.get('approvalGranted') is not False:
        raise RegistryError('invalid promotion receipt')
    before = _read(receipt_dir/'before.md',MAX_SKILL)
    after = _read(receipt_dir/'after.md',MAX_SKILL)
    if (_sha(before) != receipt['before']['files']['SKILL.md']['sha256'] or
            _sha(after) != receipt['after']['files']['SKILL.md']['sha256']):
        raise RegistryError('promotion recovery bytes changed')
    exchange = _private_directory(exchange)
    target = _target(receipt['target'])
    if exchange.is_relative_to(target):
        raise RegistryError('exchange must not be inside live skill')
    with engine.state_lock():
        if _collect(target)[0] != receipt['after']:
            raise RegistryError('only currently deployed reviewed skill version may be published')
        staging = Path(tempfile.mkdtemp(prefix='.release-',dir=exchange))
        try:
            package = export_package(target,staging/'candidate.zip')
            doc = _validate_release({'schemaVersion':1,'before':receipt['before'],
                                     'after':receipt['after'],'packageSha256':package['sha256']})
            if package['manifest'] != doc['after']:
                raise RegistryError('live package changed during publication')
            raw = canonical(doc).encode()
            digest = _sha(raw)
            _write_new(staging/'release.json',raw)
            final = exchange/digest
            if final.exists() or final.is_symlink():
                existing, _ = _release(final,digest)
                if existing != doc:
                    raise RegistryError('immutable release collision')
                return {'release':str(final),'releaseSha256':digest,'published':False}
            _fsync_dir(staging)
            staging.rename(final)
            _fsync_dir(exchange)
            return {'release':str(final),'releaseSha256':digest,'published':True,
                    'machineApprovalsChanged':False,'transportManagedExternally':True}
        finally:
            if staging.exists():
                shutil.rmtree(staging)


def _release(directory, expected):
    directory = local_path(directory)
    if directory.name != expected or not _sha_format(expected):
        raise RegistryError('content-addressed exact release required')
    if directory.is_symlink() or not directory.is_dir():
        raise RegistryError('release not yet available')
    doc = _validate_release(_pinned_json(directory/'release.json',expected))
    _,manifest,files = _load(directory/'candidate.zip',doc['packageSha256'])
    if manifest != doc['after']:
        raise RegistryError('release package and manifest disagree')
    return doc,files['SKILL.md'][0]


def inspect_release(directory, expected, target):
    doc,_ = _release(directory,expected)
    target = _target(target)
    manifest,_ = _collect(target)
    if manifest == doc['before']:
        status = 'applicable'
    elif manifest == doc['after']:
        status = 'already-current'
    else:
        status = 'local-drift'
    return {'releaseSha256':expected,'target':str(target),'status':status,
            'beforeSha256':doc['before']['files']['SKILL.md']['sha256'],
            'afterSha256':doc['after']['files']['SKILL.md']['sha256'],
            'activationGranted':False}


def deploy(directory, expected, target, receipt_dir):
    """An explicit local approval of one exact release; idempotent if current."""
    directory = local_path(directory)
    receipt_dir = local_path(receipt_dir)
    if ('.cache' not in receipt_dir.parent.parts or not receipt_dir.parent.is_dir() or
            receipt_dir.is_relative_to(directory)):
        raise RegistryError('new private local recovery path required')
    with engine.state_lock():
        doc,after = _release(directory,expected)
        target = _target(target)
        current,files = _collect(target)
        if current == doc['after']:
            return {'deployed':False,'status':'already-current','releaseSha256':expected,
                    'machineApprovalsChanged':False}
        if current != doc['before']:
            raise RegistryError('receiver baseline differs; review a new release or reconcile local edits')
        if receipt_dir.exists() or receipt_dir.is_relative_to(target):
            raise RegistryError('new recovery directory outside live skill required')
        receipt_dir.mkdir(mode=0o700)
        _write_new(receipt_dir/'before.md',files['SKILL.md'][0])
        _write_new(receipt_dir/'after.md',after)
        receipt = {'schemaVersion':1,'planSha256':expected,'target':str(target),
                   'before':doc['before'],'after':doc['after'],
                   'gate':{'source':'reviewed-pinned-release','independentlyVerified':False},
                   'approvalGranted':False}
        raw = canonical(receipt).encode()
        _write_new(receipt_dir/'receipt.json',raw)
        _fsync_dir(receipt_dir)
        _fsync_dir(receipt_dir.parent)
        _replace(target,doc['before'],doc['after'],after)
    return {'deployed':True,'releaseSha256':expected,'receipt':str(receipt_dir),
            'receiptSha256':_sha(raw),'machineApprovalsChanged':False}


def sync_tick(config, expected, exchange, recovery, max_releases=4):
    """Deploy only exact release/target pairs pinned in a reviewed local file."""
    if type(max_releases) is not int or not 1 <= max_releases <= 16:
        raise RegistryError('bounded release tick required')
    doc = _pinned_json(config,expected)
    if (set(doc) != {'schemaVersion','releases'} or doc['schemaVersion'] != 1 or
            not isinstance(doc['releases'],list) or not 1 <= len(doc['releases']) <= 128):
        raise RegistryError('reviewed release subscription required')
    exchange = _private_directory(exchange)
    recovery = _private_directory(recovery)
    if '.cache' not in recovery.parts:
        raise RegistryError('local recovery must be inside ignored private cache')
    rows = []
    seen = set()
    for row in doc['releases']:
        if (not isinstance(row,dict) or set(row) != {'releaseSha256','target'} or
                not _sha_format(row['releaseSha256']) or not isinstance(row['target'],str) or
                not Path(row['target']).is_absolute()):
            raise RegistryError('invalid exact release subscription')
        if row['target'] in seen:
            raise RegistryError('one pending release per local target required')
        seen.add(row['target'])
    # Rotate fairly across the bounded subscription, including blocked or
    # already-current entries. A pinned subscription cannot starve later
    # releases indefinitely. A prior rollback with a receipt remains blocked.
    with engine.state_lock():
        cursor = recovery/'subscription-cursor.json'
        old_sha = None
        start = 0
        if cursor.exists():
            raw = _read(cursor,MAX_REPORT)
            previous = json.loads(raw)
            old_sha = _sha(raw)
            if previous.get('subscriptionSha256') == expected:
                start = previous['nextIndex']
                if type(start) is not int or not 0 <= start < len(doc['releases']):
                    raise RegistryError('invalid release subscription cursor')
        n = len(doc['releases'])
        visited = 0
        while visited < n and len(rows) < max_releases:
            row = doc['releases'][(start+visited)%n]
            visited += 1
            digest,target = row['releaseSha256'],row['target']
            source = exchange/digest
            if not source.is_dir():
                continue
            receipt = recovery/(_sha(target.encode())[:16]+'-'+digest)
            try:
                result = deploy(source,digest,target,receipt)
                rows.append({'releaseSha256':digest,'status':result.get('status','deployed'),
                             'receipt':result.get('receipt'),'receiptSha256':result.get('receiptSha256')})
            except (RegistryError,OSError,ValueError,KeyError,TypeError):
                rows.append({'releaseSha256':digest,'status':'blocked-review-required'})
        next_state = {'schemaVersion':1,'subscriptionSha256':expected,'nextIndex':(start+visited)%n}
        if old_sha is None:
            _write_new(cursor,canonical(next_state).encode())
        else:
            atomic_json(cursor,next_state,old_sha)
    return {'results':rows,'machineApprovalsChanged':False,'unapprovedReleasesIgnored':True}
