"""Symmetric, offline Git-bundle exchange of versioned nonsecret registry layers.

Local machine bindings and credential archives never enter this repository.
Incoming changes are validated and merge-previewed before touching working files.
"""
from copy import deepcopy
import json
import contextlib
import fcntl
import functools
import threading
import os
from pathlib import Path
import re
import shutil
import subprocess
from .core import RegistryError,canonical,load,validate


def _git(repo,*args,ok=(0,)):
    result=subprocess.run([shutil.which('git') or 'git','-C',str(repo),'-c','user.name=Capability Registry Peer',
                           '-c','user.email=capreg-peer@localhost',*args],capture_output=True,text=True,timeout=30)
    if result.returncode not in ok:raise RegistryError('peer Git operation failed; raw output suppressed')
    return result


def _repo(repo):
    path=Path(repo).expanduser().resolve()
    marker=path/'.git/capreg-peer.json'
    if not marker.is_file() or (path/'.git').is_symlink():raise RegistryError('dedicated initialized capability peer repository required')
    branch=_git(path,'symbolic-ref','-q','HEAD',ok=(0,1)).stdout.strip()
    if branch!='refs/heads/main':raise RegistryError('peer operations require main; off-branch/detached work preserved')
    return path


_LOCKS=threading.local()

@contextlib.contextmanager
def peer_lock(repo):
    path=_repo(repo);key=str(path)
    held=getattr(_LOCKS,'held',{})
    if key in held:
        yield path;return
    lock=path/'.git/capreg-sync.lock'
    if lock.is_symlink():raise RegistryError('peer lock symlink refused')
    fd=os.open(lock,os.O_CREAT|os.O_RDWR,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RegistryError('peer operation busy; retry safely later') from None
        held[key]=fd;_LOCKS.held=held
        try:yield path
        finally:held.pop(key,None)
    finally:os.close(fd)


def guarded(function):
    @functools.wraps(function)
    def wrapper(repo,*args,**kwargs):
        with peer_lock(repo):return function(repo,*args,**kwargs)
    return wrapper


def _clean(repo):
    if _git(repo,'status','--porcelain').stdout:raise RegistryError('peer working tree has uncommitted changes; preserve and resolve first')


def portable_layer(source):
    doc=deepcopy(load(source))
    if doc['layer']=='machine':raise RegistryError('machine layers stay local; never peer-sync them')
    doc.pop('resolution',None);omissions=[]
    for ident,entry in doc.get('capabilities',{}).items():
        for field in ('command','args','cwd','operations','skillqContract'):
            if field in entry:entry.pop(field);omissions.append({'id':ident,'field':field})
        if entry.get('runtimeScope')=='host-local' or (entry.get('kind') in ('mcp','connector') and entry.get('url','').startswith('http://')):
            if 'url' in entry:entry.pop('url');omissions.append({'id':ident,'field':'url'})
        locator=entry.get('locator','')
        if locator and not locator.startswith('skillq:'):
            entry.pop('locator');omissions.append({'id':ident,'field':'locator'})
        if entry.get('provenance') and not entry.get('catalog'):
            # Keep provider/account identities, but machine source paths stay local.
            entry['provenance']={**entry['provenance'],'source':'reviewed-peer-layer'}
    validate(doc)
    return doc,omissions


def init_peer(repo,peer):
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,39}',peer):raise RegistryError('invalid peer name')
    path=Path(repo).expanduser()
    if path.exists():raise RegistryError('new nonexisting peer repository required')
    path.mkdir(parents=False)
    _git(path,'init','--initial-branch=main')
    (path/'.git/capreg-peer.json').write_text(canonical({'schemaVersion':1,'peer':peer}))
    return {'repository':str(path),'peer':peer,'permanentMaster':False}


@guarded
def put_layer(repo,label,source):
    repo=_repo(repo);_clean(repo)
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_.-]{0,79}',label):raise RegistryError('safe layer label required')
    doc,omissions=portable_layer(source);folder=repo/'layers';folder.mkdir(exist_ok=True)
    path=folder/(label+'.json')
    if path.is_symlink():raise RegistryError('peer layer symlink refused')
    before=path.read_text() if path.exists() else None;after=canonical(doc)
    if before==after:return {'changed':False,'omissions':omissions,'commit':_git(repo,'rev-parse','HEAD').stdout.strip()}
    path.write_text(after);_git(repo,'add','--','layers/'+path.name)
    _git(repo,'commit','-m','Update reviewed registry layer '+label)
    return {'changed':True,'commit':_git(repo,'rev-parse','HEAD').stdout.strip(),'omissions':omissions}


def _validate_tree(repo,tree):
    lines=_git(repo,'ls-tree','-r',tree).stdout.splitlines()
    if not lines or len(lines)>1000:raise RegistryError('bounded registry layer tree required')
    for line in lines:
        metadata,name=line.split('\t',1);mode,kind,oid=metadata.split()
        if mode!='100644' or kind!='blob' or not re.fullmatch(r'layers/[a-zA-Z][a-zA-Z0-9_.-]{0,79}\.json',name):
            raise RegistryError('incoming tree includes non-registry file, mode or symlink')
        content=_git(repo,'cat-file','blob',oid).stdout
        if len(content)>2_000_000:raise RegistryError('incoming registry layer too large')
        doc=validate(json.loads(content))
        if doc['layer']=='machine':raise RegistryError('incoming machine layer refused')
        for entry in doc.get('capabilities',{}).values():
            if any(f in entry for f in ('command','args','cwd','operations','skillqContract')) or (entry.get('locator') and not entry['locator'].startswith('skillq:')):
                raise RegistryError('incoming machine/runtime binding refused')


def _validate_history(repo,ref):
    commits=_git(repo,'rev-list',ref).stdout.splitlines()
    if len(commits)>1000:raise RegistryError('peer history exceeds reviewed bound')
    for commit in commits:_validate_tree(repo,commit)


@guarded
def export_peer(repo,out):
    repo=_repo(repo);_clean(repo);_validate_history(repo,'HEAD')
    out=Path(out).expanduser().resolve()
    if out.exists() or out.is_relative_to(repo):raise RegistryError('new output outside peer repository required')
    _git(repo,'bundle','create',str(out),'main');os.chmod(out,0o600)
    return {'bundle':str(out),'commit':_git(repo,'rev-parse','HEAD').stdout.strip(),'credentialsIncluded':False}


@guarded
def import_peer(repo,bundle,peer):
    repo=_repo(repo);_clean(repo)
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,39}',peer):raise RegistryError('invalid peer name')
    bundle=Path(bundle).expanduser().resolve()
    if not bundle.is_file() or bundle.stat().st_size>20_000_000:raise RegistryError('bounded local Git bundle required')
    _git(repo,'bundle','verify',str(bundle))
    refs=_git(repo,'bundle','list-heads',str(bundle)).stdout.splitlines()
    if len(refs)!=1 or refs[0].split()[1]!='refs/heads/main':raise RegistryError('bundle must contain only main')
    ref='refs/capreg/incoming/'+peer
    _git(repo,'fetch','--no-tags',str(bundle),'refs/heads/main:'+ref)
    incoming=_git(repo,'rev-parse',ref).stdout.strip();_validate_history(repo,incoming)
    return {'incoming':incoming,'reference':ref,'workingFilesChanged':False}


@guarded
def preview_peer(repo,peer):
    repo=_repo(repo);_clean(repo)
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,39}',peer):raise RegistryError('invalid peer name')
    ref='refs/capreg/incoming/'+peer;head=_git(repo,'rev-parse','HEAD').stdout.strip()
    incoming=_git(repo,'rev-parse',ref).stdout.strip();_validate_history(repo,incoming)
    _git(repo,'merge-base',head,incoming)
    result=_git(repo,'merge-tree','--write-tree','--name-only',head,incoming,ok=(0,1));lines=result.stdout.splitlines()
    if result.returncode:
        conflicts=[]
        for line in lines[1:]:
            if not line:break
            if re.fullmatch(r'layers/[a-zA-Z][a-zA-Z0-9_.-]{0,79}\.json',line):conflicts.append(line)
        return {'mergeable':False,'head':head,'incoming':incoming,'conflicts':conflicts,'workingFilesChanged':False}
    tree=lines[0];_validate_tree(repo,tree)
    return {'mergeable':True,'head':head,'incoming':incoming,'tree':tree,'workingFilesChanged':False}


@guarded
def merge_peer(repo,peer,expected_head,expected_incoming):
    repo=_repo(repo);plan=preview_peer(repo,peer)
    if plan['head']!=expected_head or plan['incoming']!=expected_incoming:raise RegistryError('peer changed after preview; review again')
    if not plan['mergeable']:raise RegistryError('peer conflict; no files changed or implicit last-write-wins')
    _git(repo,'merge','--no-edit','--ff',plan['incoming'])
    return {'merged':True,'commit':_git(repo,'rev-parse','HEAD').stdout.strip(),'credentialsIncluded':False}


def seed_peer(repo,bundle,peer):
    init_peer(repo,peer);repo=_repo(repo)
    bundle=Path(bundle).expanduser().resolve()
    _git(repo,'bundle','verify',str(bundle))
    refs=_git(repo,'bundle','list-heads',str(bundle)).stdout.splitlines()
    if len(refs)!=1 or refs[0].split()[1]!='refs/heads/main':raise RegistryError('bundle must contain only main')
    _git(repo,'fetch','--no-tags',str(bundle),'refs/heads/main:refs/capreg/seed')
    _validate_history(repo,'refs/capreg/seed');_git(repo,'reset','--hard','refs/capreg/seed')
    return {'repository':str(repo),'commit':_git(repo,'rev-parse','HEAD').stdout.strip(),'permanentMaster':False}


def split_layers(source,portable_out,machine_out):
    original=load(source)
    if original['layer']!='global':raise RegistryError('split a reviewed global inventory; keep project layers explicit')
    shared,omissions=portable_layer(source);machine={'schemaVersion':1,'layer':'machine','capabilities':{}}
    for ident,entry in original.get('capabilities',{}).items():
        delta={k:v for k,v in entry.items() if k not in shared['capabilities'][ident] or shared['capabilities'][ident][k]!=v}
        if delta:machine['capabilities'][ident]=delta
    if 'instance' in shared:machine['instance']=shared.pop('instance')
    validate(shared);validate(machine)
    targets=[Path(p).expanduser().resolve() for p in (portable_out,machine_out)]
    if targets[0]==targets[1] or any(p.exists() or not p.parent.is_dir() for p in targets):
        raise RegistryError('two new distinct output files in existing directories required')
    for target,document in zip(targets,(shared,machine)):
        with target.open('x') as stream:os.chmod(target,0o600);stream.write(canonical(document))
    return {'portableLayer':str(targets[0]),'machineLayer':str(targets[1]),'machineFields':len(omissions),'credentialsIncluded':False}
