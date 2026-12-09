"""Opt-in exact-file polling. Native changes become proposals, never execution."""
import hashlib,json,os,time
from pathlib import Path
from .core import RegistryError,canonical,load,resolve
from .managed import local_path
from .operations import atomic_json,digest
from .interop import kind,source,observed
from .proposals import directory,write

def init(state,targets,queue,capture_existing=False):
    p=local_path(state)
    if p.exists():raise RegistryError('new scoped watcher state required')
    if not isinstance(targets,list) or not 1<=len(targets)<=16:raise RegistryError('explicit bounded config allowlist required')
    rows=[]
    for target in targets:
        if set(target)!={'path','harness'}:raise RegistryError('explicit config path and harness required')
        kind(target['harness']);file,raw=source(target['path']);entries=observed(raw,target['harness'])
        rows.append({'path':str(file),'harness':target['harness'],'committedSha256':'unobserved' if capture_existing else hashlib.sha256(raw).hexdigest(),
                     'entries':{} if capture_existing else entries,'pendingSha256':None,'pendingSince':None,'originSha256':None})
    if len({r['path'] for r in rows})!=len(rows):raise RegistryError('duplicate watcher paths refused')
    data={'schemaVersion':1,'targets':rows,'queue':str(directory(queue)),'enabled':False}
    p.parent.mkdir(parents=True,exist_ok=True,mode=0o700);p.write_text(canonical(data));p.chmod(0o600)
    return {'initialized':True,'backgroundWatcherStarted':False,'targets':len(rows)}

def read(state):
    p=local_path(state)
    if not p.is_file() or p.stat().st_size>250000:raise RegistryError('bounded existing watcher state required')
    raw=p.read_bytes();d=json.loads(raw)
    if set(d)!={'schemaVersion','targets','queue','enabled'} or d['schemaVersion']!=1 or not 1<=len(d['targets'])<=16:
        raise RegistryError('invalid local watch state')
    for t in d['targets']:
        kind(t['harness'])
        config=Path(t['path'])
        if not config.is_absolute() or any(x.is_symlink() for x in (config,*config.parents)):
            raise RegistryError('invalid scoped config path')
    directory(d['queue'])
    return p,d,hashlib.sha256(raw).hexdigest()

def expect_origin(state,path,expected):
    p,d,old=read(state);matches=[t for t in d['targets'] if t['path']==str(Path(path))]
    if len(matches)!=1:raise RegistryError('registry write must match one explicitly watched file')
    matches[0]['originSha256']=expected
    atomic_json(p,d,old)

def tick(state,configs,now=None,settle=1.0):
    if settle<1:raise RegistryError('watcher settle interval must be at least one second')
    now=time.time() if now is None else now
    p,d,old=read(state);doc=resolve([load(x) for x in configs])
    result={'proposals':[],'unavailable':0,'coalescing':0,'feedbackSuppressed':0,'applied':False,'activated':False}
    for t in d['targets']:
        try:
            file,raw=source(t['path']);current=hashlib.sha256(raw).hexdigest()
            entries=observed(raw,t['harness'])
            if file.read_bytes()!=raw:raise RegistryError('atomic save in progress')
        except (RegistryError,OSError,ValueError):
            t['pendingSha256']=None;t['pendingSince']=None;result['unavailable']+=1;continue
        if current==t['committedSha256']:
            t['pendingSha256']=None;t['pendingSince']=None;continue
        if t.get('originSha256')==current:
            t.update({'committedSha256':current,'entries':entries,'pendingSha256':None,'pendingSince':None,'originSha256':None})
            result['feedbackSuppressed']+=1;continue
        if t['pendingSha256']!=current:
            t['pendingSha256']=current;t['pendingSince']=now;result['coalescing']+=1;continue
        if now-t['pendingSince']<settle:result['coalescing']+=1;continue
        prior=t['entries'];batch=[]
        for name in sorted(set(prior)|set(entries)):
            if prior.get(name)==entries.get(name):continue
            operation='add-or-update' if name in entries else 'remove-local-binding'
            # Harness/name identity avoids implicit cross-client ownership merges.
            ident='mcp.'+t['harness']+'-'+name
            entry={'kind':'mcp','title':name.replace('_',' ').replace('-',' '),'portability':'portable',
                   'setup':{'vendor':t['harness'],'steps':['manual-vendor-setup','review-tools','activate-locally']}}
            change='added' if name not in prior else 'removed' if name not in entries else 'edited'
            observation={'change':change}
            for suffix,row in [('Before',prior.get(name)),('After',entries.get(name))]:
                if row:
                    observation['transport'+suffix]=row['transport'];observation['enabled'+suffix]=row['enabled']
            staged=write(d['queue'],doc,ident,entry,operation,current,dedupe=True,observation=observation)
            batch.append({**staged,'id':ident,'operation':operation,
                          'nativeChange':change})
        result['proposals'].extend(batch)
        # Commit snapshot only after all staged files are durably written.
        t.update({'committedSha256':current,'entries':entries,'pendingSha256':None,'pendingSince':None,'originSha256':None})
    atomic_json(p,d,old)
    return result

def run(state,configs,iterations=1,interval=1):
    if interval<1 or iterations<1:raise RegistryError('bounded watcher cadence required')
    rows=[]
    for i in range(iterations):
        rows.append(tick(state,configs))
        if i+1<iterations:time.sleep(interval)
    return {'iterations':rows,'backgroundWatcherInstalled':False}


def serve(state,configs,interval=1,stop=None,emit=None):
    # Explicit foreground service only. Never register an OS daemon or native hook.
    if interval<1:raise RegistryError('watch interval must be at least one second')
    count=0
    try:
        while stop is None or not stop():
            result=tick(state,configs);count+=1
            if emit and (result['proposals'] or result['unavailable']):emit(result)
            time.sleep(interval)
    except KeyboardInterrupt:pass
    return {'polls':count,'stopped':True,'backgroundWatcherInstalled':False}
