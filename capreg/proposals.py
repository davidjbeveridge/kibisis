"""Untrusted metadata staging, never apply/install/approval via MCP."""
import hashlib,json,os,re,secrets
from pathlib import Path
from .core import RegistryError,canonical,load
from .managed import local_path,fingerprint
from .catalog import candidate
from .operations import digest

def directory(value):
    p=local_path(value)
    # Do not allow a sync checkout or a native config directory to become a queue.
    p.mkdir(parents=True,exist_ok=True,mode=0o700)
    if not p.is_dir() or p.stat().st_mode & 0o077:raise RegistryError('local proposal directory required')
    return p

def stage(doc,profile,ident,entry):
    if doc.get('profiles',{}).get(profile,{}).get('canPropose') is not True:
        raise RegistryError('proposal staging not authorized for profile')
    location=os.environ.get('CAPREG_PROPOSAL_DIR')
    if not location:raise RegistryError('operator-selected local proposal queue required')
    return write(directory(location),doc,ident,entry)

def write(queue,doc,ident,entry,operation='add-or-update',source_digest=None,dedupe=False,observation=None):
    clean=candidate(ident,entry)
    value={'schemaVersion':1,'id':ident,'entry':clean,'operation':operation,
           'baseEntrySha256':fingerprint(doc['capabilities'][ident]) if ident in doc['capabilities'] else None,
           'trust':'untrusted-unapplied','machineApproved':False}
    if source_digest:value['sourceConfigSha256']=source_digest
    if observation:value['nativeObservation']=observation
    raw=canonical(value).encode()
    folder=directory(queue)
    if len(list(folder.iterdir()))>=1000:raise RegistryError('proposal queue is full; operator review required')
    name=hashlib.sha256(raw).hexdigest()[:32] if dedupe else secrets.token_hex(16)
    p=folder/(name+'.json')
    if p.is_symlink():raise RegistryError('proposal link refused')
    if dedupe and p.is_file():
        if p.read_bytes()!=raw:raise RegistryError('proposal deduplication conflict')
        return {'proposalId':name,'proposalSha256':hashlib.sha256(raw).hexdigest(),'status':'staged-for-review','machineApproved':False,'applied':False,'installed':False}
    with p.open('xb') as f:os.chmod(p,0o600);f.write(raw)
    return {'proposalId':name,'proposalSha256':hashlib.sha256(raw).hexdigest(),'status':'staged-for-review',
            'machineApproved':False,'applied':False,'installed':False}

def read(queue,ident,expected):
    if not re.fullmatch('[a-f0-9]{32}',ident):raise RegistryError('safe proposal ID required')
    p=directory(queue)/(ident+'.json')
    if p.is_symlink() or not p.is_file() or p.stat().st_size>64000 or digest(p)!=expected:raise RegistryError('review exact bounded proposal hash')
    value=json.loads(p.read_text())
    allowed={'schemaVersion','id','entry','operation','baseEntrySha256','trust','machineApproved','sourceConfigSha256','nativeObservation'}
    if set(value)-allowed or value.get('trust')!='untrusted-unapplied' or value.get('machineApproved') is not False:
        raise RegistryError('invalid staged proposal')
    if value.get('schemaVersion')!=1 or value.get('operation') not in ('add-or-update','remove-local-binding'):
        raise RegistryError('invalid proposal operation')
    if value.get('sourceConfigSha256') is not None and not re.fullmatch('[a-f0-9]{64}',value['sourceConfigSha256']):
        raise RegistryError('invalid native observation hash')
    observation=value.get('nativeObservation',{})
    if not isinstance(observation,dict) or set(observation)-{'change','transportBefore','transportAfter','enabledBefore','enabledAfter'}:
        raise RegistryError('invalid native observation')
    for k,v in observation.items():
        if k=='change' and v not in ('added','edited','removed'):raise RegistryError('invalid native change')
        if k.startswith('transport') and v not in ('local','remote'):raise RegistryError('invalid transport observation')
        if k.startswith('enabled') and type(v) is not bool:raise RegistryError('invalid enable observation')
    # Revalidate even after an agent or another same-user process edits its queue.
    clean={k:v for k,v in value['entry'].items() if k!='provenance'}
    clean=candidate(value['id'],clean)
    if clean!=value['entry']:raise RegistryError('proposal projection changed')
    return value

def review(paths,target,queue,proposal,expected,owner,out):
    from .core import resolve
    from .reconcile import preview
    value=read(queue,proposal,expected)
    if value['operation']!='add-or-update':
        raise RegistryError('native removal is a local deactivation suggestion, not global catalog deletion')
    current=resolve([load(p) for p in paths])['capabilities'].get(value['id'])
    if (fingerprint(current) if current else None)!=value['baseEntrySha256']:
        raise RegistryError('catalog changed since proposal; explicit rebase/review required')
    # This is operator-only; MCP has no access to this entry point.
    root=local_path(out)
    file=root.with_name(root.name+'.candidate.json')
    if file.exists():raise RegistryError('use a new review output')
    file.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{value['id']:value['entry']}}))
    file.chmod(0o600)
    return preview(paths,target,file,value['id'],owner,root)
