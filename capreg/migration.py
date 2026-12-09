"""Copy-only skill preservation. This is not a replacement skill manager.

Sources are never edited or removed. Feed the resulting directory to existing Skillq.
"""
import hashlib
import json
from pathlib import Path
import shutil
from .core import RegistryError, canonical
from .operations import atomic_json, digest


def manifest(root):
    root=Path(root).expanduser().resolve()
    if not root.is_dir(): raise RegistryError('source directory missing')
    records=[]
    for path in sorted(root.iterdir()):
        if path.name.startswith('.'): continue
        if path.is_symlink() and not path.exists():
            records.append({'name':path.name,'status':'broken-symlink','link':str(path.readlink())});continue
        if not path.is_dir() or not (path/'SKILL.md').is_file():continue
        resolved=path.resolve();files={};modes={};excluded=[]
        def walk(directory, prefix=Path(), ancestors=()):
            actual=directory.resolve()
            if actual in ancestors: raise RegistryError('skill directory symlink cycle')
            if not actual.is_relative_to(resolved): raise RegistryError('skill external resource link')
            for file in sorted(directory.iterdir()):
                relative=prefix/file.name
                if file.name in ('.git','.env','auth.json','credentials.json'):
                    excluded.append(str(relative));continue
                if file.is_symlink() and (not file.exists() or not file.resolve().is_relative_to(resolved)):
                    raise RegistryError('skill contains external or broken resource symlink')
                if file.is_dir():walk(file,relative,(*ancestors,actual))
                elif file.is_file():
                    files[str(relative)]=digest(file);modes[str(relative)]=file.stat().st_mode & 0o777
                else:raise RegistryError('unsupported skill resource type')
        walk(resolved)
        records.append({'name':path.name,'status':'available','source':str(path),'resolvedSource':str(resolved),
                        'files':files,'modes':modes,'excluded':excluded,'sha256':hashlib.sha256(canonical(files).encode()).hexdigest()})
    return {'schemaVersion':1,'sourceRoot':str(root),'records':records}


def migrate(source, destination):
    snapshot=manifest(source);destination=Path(destination).expanduser()
    source=Path(source).expanduser().resolve()
    if destination.is_symlink() or destination.resolve()==source or destination.resolve().is_relative_to(source):
        raise RegistryError('destination must be separate from source')
    destination=destination.resolve()
    # Preflight every file before writing anything. Never replace a collision.
    pending=[];preserved=0
    for record in snapshot['records']:
        if record['status']!='available':continue
        target=destination/record['name']
        if target.is_symlink():raise RegistryError('destination skill symlink refused')
        for name,hash_ in record['files'].items():
            final=target/name
            if any(p.is_symlink() for p in (final,*final.parents) if p!=destination.parent):
                raise RegistryError('destination symlink refused')
            if final.exists():
                if not final.is_file() or digest(final)!=hash_ or (final.stat().st_mode & 0o777)!=record['modes'][name]:raise RegistryError('skill collision; original and destination preserved')
                preserved+=1
            else:pending.append((Path(record['resolvedSource'])/name,final,hash_))
    state=destination/'.capreg-migration.json'
    if state.exists() and json.loads(state.read_text())!=snapshot:
        raise RegistryError('source provenance changed; review before copying')
    destination.mkdir(parents=True,exist_ok=True)
    for original,final,hash_ in pending:
        if digest(original)!=hash_:raise RegistryError('source changed after manifest; retry')
        final.parent.mkdir(parents=True,exist_ok=True)
        with original.open('rb') as src,final.open('xb') as dst:shutil.copyfileobj(src,dst)
        final.chmod(original.stat().st_mode & 0o777)
        if digest(final)!=hash_:raise RegistryError('copied file hash mismatch')
    for record in snapshot['records']:
        if record['status']!='available':continue
        for name,hash_ in record['files'].items():
            copied=destination/record['name']/name
            if digest(copied)!=hash_ or (copied.stat().st_mode & 0o777)!=record['modes'][name]:
                raise RegistryError('destination verification failed')
    # Ensure provenance cannot silently drift on a repeat run.
    state=destination/'.capreg-migration.json'
    if state.exists():
        previous=json.loads(state.read_text())
        if previous!=snapshot:raise RegistryError('source provenance changed; retain prior manifest and review')
    else:atomic_json(state,snapshot)
    return {'copiedFiles':len(pending),'preservedFiles':preserved,'sourceUnchanged':manifest(source)==snapshot,
            'brokenSymlinks':sum(r['status']=='broken-symlink' for r in snapshot['records']),
            'skills':sum(r['status']=='available' for r in snapshot['records']),'manifest':str(state)}
