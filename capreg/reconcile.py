"""Reviewable local-to-desired metadata writeback; no local runtime promotion."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

from .core import RegistryError,canonical,load,resolve
from .managed import fingerprint
from .operations import atomic_json,digest
from .operator import create,read_local
from .peers import portable_layer,peer_lock


def _lock(target):
    for parent in Path(target).parents:
        if (parent/'.git/capreg-peer.json').is_file():return peer_lock(parent)
    return nullcontext()


def preview(paths,target,candidate,ident,owner,out):
    if not owner.strip() or len(owner)>100:raise RegistryError('explicit reviewed owner required')
    selected=Path(target).expanduser()
    if not selected.is_absolute() or any(p.is_symlink() for p in (selected,*selected.parents)):
        raise RegistryError('metadata target must be an absolute nonsymlink path')
    paths=[str(Path(p).expanduser().resolve()) for p in paths]
    if str(selected) not in paths:raise RegistryError('ownership target must be an explicit input layer')
    documents=[load(p) for p in paths];index=paths.index(str(selected))
    if documents[index]['layer']!='global':raise RegistryError('writeback requires the global ownership layer')
    source=load(candidate)
    if set(source['capabilities'])!={ident} or source.get('profiles') or source.get('defaults'):
        raise RegistryError('review one candidate capability without profile/default edits')
    entry=source['capabilities'][ident]
    if entry.get('catalog') or entry['kind'] not in ('cli','mcp','connector','skill','plugin','mod'):
        raise RegistryError('this writeback supports installed capability metadata only')
    projected,removed=portable_layer(candidate);entry=deepcopy(projected['capabilities'][ident])
    old=documents[index]['capabilities'].get(ident)
    if old and old.get('owner') not in (None,owner):raise RegistryError('existing reviewed ownership differs; no override')
    if old and old.get('kind')!=entry['kind']:raise RegistryError('capability kind changes require a separate migration')
    entry['owner']=owner;documents[index]['capabilities'][ident]=entry
    resolved=resolve(documents)
    from .inference_boundary import legacy_warnings
    value={'warnings':legacy_warnings(resolved), 'schemaVersion':1,'paths':paths,'target':str(selected),'candidate':str(Path(candidate).resolve()),
           'id':ident,'owner':owner,'inputSha256':{p:digest(p) for p in paths},'candidateSha256':digest(candidate),
           'previousEntrySha256':fingerprint(old) if old else None,'entry':entry,
           'removedMachineFields':removed,'machineApproved':False,'exposureChanged':False,
           'diff':{'before':old,'after':entry}}
    return create(out,value)


def apply(plan,expected):
    if digest(plan)!=expected:raise RegistryError('review exact metadata writeback plan hash')
    value=read_local(plan);target=Path(value['target'])
    with _lock(target):
        if any(digest(p)!=sha for p,sha in value['inputSha256'].items()) or digest(value['candidate'])!=value['candidateSha256']:
            raise RegistryError('candidate or registry changed; regenerate writeback preview')
        # Re-derive the sanitized projection, rather than trusting edited plan fields.
        from tempfile import TemporaryDirectory
        with TemporaryDirectory(prefix='capreg-reconcile-') as scratch:
            check=Path(scratch).resolve()/'plan.json'
            preview(value['paths'],value['target'],value['candidate'],value['id'],value['owner'],check)
            if read_local(check)!=value:raise RegistryError('writeback plan is not the exact derived metadata change')
        doc=load(target);doc['capabilities'][value['id']]=value['entry']
        result=atomic_json(target,doc,value['inputSha256'][str(target)])
    return {**result,'machineApproved':False,'exposureChanged':False,'syncRequiresReviewedCommit':True}


def rollback(paths,target,backup,expected):
    target=Path(target).resolve();backup=Path(backup).resolve()
    if str(target) not in [str(Path(p).resolve()) for p in paths]:raise RegistryError('explicit input ownership target required')
    with _lock(target):
        if backup.parent!=target.parent or backup.name!=target.name+'.backup-'+digest(backup)[:16]:
            raise RegistryError('exact content-addressed metadata backup required')
        previous=load(backup)
        documents=[previous if Path(p).resolve()==target else load(p) for p in paths]
        resolve(documents)
        return atomic_json(target,previous,expected)
