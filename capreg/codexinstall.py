"""Add one narrow saved MCP entry, with encrypted recovery and guarded rollback.

No model/provider, native MCP, plugin, approval or credential configuration changes.
Compare-before-replace detects intervening edits; unrelated writers do not share
our advisory lock, so this is not an OS-wide transactional CAS primitive.
"""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import tempfile
import tomllib
from .core import RegistryError, canonical, load, resolve
from .credentials import _binary, _new_bytes, _outside_git, identity_recipient
from .runtime import exposed, mcp_command

NAME='capability_registry'
TOOLS=['capability_search','cli_version','capability_execute']


def digest(raw):return hashlib.sha256(raw).hexdigest()



def toml_value(value):
    if isinstance(value,dict):return '{'+','.join(json.dumps(k)+'='+toml_value(v) for k,v in value.items())+'}'
    if isinstance(value,list):return '['+','.join(toml_value(v) for v in value)+']'
    if not isinstance(value,(str,bool,int,float)):raise RegistryError('unsupported native configuration value')
    return json.dumps(value)

def _source(config):
    config=Path(config).expanduser()
    if config.is_symlink() or not config.is_file() or config.name!='config.toml':
        raise RegistryError('existing regular native config.toml required')
    config=config.resolve()
    raw=config.read_bytes()
    if len(raw)>2_000_000:raise RegistryError('native config exceeds bound')
    return config,raw,tomllib.loads(raw.decode())


def _replace(config, expected, raw):
    # Stage and fsync before the final compare. Never clobber detected user edits.
    mode=stat.S_IMODE(config.stat().st_mode)
    fd,name=tempfile.mkstemp(prefix='.capreg-stage-',dir=config.parent)
    try:
        with os.fdopen(fd,'wb') as out:
            os.fchmod(out.fileno(),mode);out.write(raw);out.flush();os.fsync(out.fileno())
        if config.is_symlink() or digest(config.read_bytes())!=expected:
            raise RegistryError('native config changed concurrently; no replacement')
        os.replace(name,config)
        directory=os.open(config.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if os.path.exists(name):os.unlink(name)


def server_entry(configs,profile,sdk,node,python,state=None):
    doc=resolve([load(p) for p in configs])
    if state is not None:
        from .managed import machine_state,local_path
        machine_state(state)
        if any(not Path(p).is_absolute() or not Path(p).is_file() for p in (node,python)):
            raise RegistryError('explicit installed Node and Python executables required')
        selected=doc.get('profiles',{}).get(profile,{})
        if selected.get('harness')!='codex' or selected.get('approvedInstalled') is not True:
            raise RegistryError('managed Codex profile and explicit local ledger required')
        if selected.get('catalogAccess') is not True and not selected.get('expose'):
            raise RegistryError('managed catalog or explicit exposure required')
        command=mcp_command(configs,profile,sdk,node=node);command[3]=str(python)
        return {'command':node,'args':command[1:],
                'enabled_tools':TOOLS+['skill_read','upstream_tools','upstream_call']+(['catalog_search','catalog_describe'] if selected.get('catalogAccess') is True else []),
                'startup_timeout_sec':20,'tool_timeout_sec':45,'env':{'CAPREG_READ_ONLY_CEILING':'1','CAPREG_MACHINE_STATE':str(local_path(state))}}
    caps=exposed(doc,profile)

    if doc['profiles'][profile]['harness']!='codex' or not caps:
        raise RegistryError('nonempty Codex profile required')
    # Persist only explicit read-only local operations. No upstream/imported access.
    for entry in caps.values():
        if entry['kind']!='cli' or entry.get('omissions') or not entry.get('enabled',True):
            raise RegistryError('saved initial profile accepts reviewed local CLIs only')
        if not entry.get('versionProbe') and not entry.get('operations'):
            raise RegistryError('empty CLI contract')
        if any(op.get('readOnly') is not True for op in entry.get('operations',{}).values()):
            raise RegistryError('saved initial profile requires read-only operations')
    for path in (node,python):
        if not Path(path).is_absolute() or not Path(path).is_file():raise RegistryError('installed absolute runtime required')
    command=mcp_command(configs,profile,sdk,node=node);command[3]=str(python)
    return {'command':command[0],'args':command[1:],'enabled_tools':TOOLS,
            'startup_timeout_sec':20,'tool_timeout_sec':45,'env':{'CAPREG_READ_ONLY_CEILING':'1'}}


def owned_entry(entry):
    if not isinstance(entry,dict) or set(entry)-{'command','args','env','enabled_tools','startup_timeout_sec','tool_timeout_sec'}:return False
    args=entry.get('args',[])
    if Path(entry.get('command','')).name not in ('node','node.exe') or not isinstance(args,list) or len(args)<5:return False
    if not all(isinstance(x,str) and '\n' not in x for x in args):return False
    if Path(args[0]).name!='mcp_server.mjs' or Path(args[0]).parent.name!='capreg':return False
    if any(not Path(x).is_absolute() for x in (args[0],args[1],args[2],*args[4:])):return False
    env=entry.get('env',{})
    if not isinstance(env,dict):return False
    if set(env)-{'CAPREG_READ_ONLY_CEILING','CAPREG_MACHINE_STATE'} or env.get('CAPREG_READ_ONLY_CEILING')!='1':return False
    if 'CAPREG_MACHINE_STATE' in env:
        from .managed import local_path
        try:local_path(env['CAPREG_MACHINE_STATE'])
        except (RegistryError,TypeError):return False
    tools=entry.get('enabled_tools',[])
    if not isinstance(tools,list) or not all(isinstance(t,str) for t in tools):return False
    return set(tools)<=set(TOOLS+['skill_read','upstream_tools','upstream_call','catalog_search','catalog_describe'])

def replace_entry(raw,data,entry):
    block='[mcp_servers.capability_registry]\n'+''.join(k+' = '+toml_value(v)+'\n' for k,v in entry.items())
    if NAME not in data.get('mcp_servers',{}):candidate=raw+b'\n'+block.encode()
    else:
        # Accept generated table forms only. Semantic comparison rejects multiline-string
        # lookalikes, interleaving and ambiguous layouts instead of guessing offsets.
        headers=[];offset=0
        for line in raw.splitlines(keepends=True):
            text=line.decode()
            if re.fullmatch(r'\s*\[.*\]\s*(?:#.*)?(?:\n)?',text):
                try:d=tomllib.loads(text+'\n__capreg_table_marker__ = true\n')
                except tomllib.TOMLDecodeError:offset+=len(line);continue
                path=[]
                while isinstance(d,dict) and '__capreg_table_marker__' not in d and len(d)==1:
                    key=next(iter(d));path.append(key);d=d[key]
                    if isinstance(d,list) and d:d=d[0]
                headers.append((offset,path))
            offset+=len(line)
        target=['mcp_servers',NAME];starts=[i for i,(_,path) in enumerate(headers) if path==target]
        if len(starts)!=1:raise RegistryError('registry table layout requires explicit migration')
        start=starts[0];end=start+1
        while end<len(headers) and headers[end][1][:2]==target:end+=1
        if any(path[:2]==target for _,path in headers[end:]):raise RegistryError('interleaved registry tables refused')
        left=headers[start][0];right=headers[end][0] if end<len(headers) else len(raw)
        tail=raw[left:right].splitlines(keepends=True)
        while tail and (not tail[-1].strip() or tail[-1].lstrip().startswith(b'#')):right-=len(tail.pop())
        candidate=raw[:left]+block.encode()+raw[right:]
    expected=deepcopy(data);expected.setdefault('mcp_servers',{})[NAME]=entry
    if tomllib.loads(candidate.decode())!=expected:raise RegistryError('native preservation check failed; no replacement')
    return candidate

def preview(config,configs,profile,sdk,node,python,state,out,replace_owned=False):
    from .operator import create
    config,raw,data=_source(config);entry=server_entry(configs,profile,sdk,node,python,state)
    old=data.get('mcp_servers',{}).get(NAME)
    if old is not None and old!=entry and (not replace_owned or not owned_entry(old)):
        raise RegistryError('recognized registry ownership and explicit replacement required')
    after=replace_entry(raw,data,entry)
    value={'schemaVersion':1,'config':str(config),'configs':[str(Path(p).resolve()) for p in configs],
           'profile':profile,'sdk':str(Path(sdk).resolve()),'node':node,'python':python,'state':str(Path(state).resolve()),
           'replaceOwned':replace_owned,'beforeSha256':digest(raw),'afterSha256':digest(after),'entry':entry,
           'inputPins':{str(Path(p).resolve()):digest(Path(p).read_bytes()) for p in [*configs,state]},
           'replacesOwnedEntry':old is not None and old!=entry,'modelProviderSettingsChanged':False,'credentialChanges':False}
    return create(out,value)

def apply_plan(plan,expected,identity,backup):
    from .operator import read_local
    if digest(Path(plan).read_bytes())!=expected:raise RegistryError('review exact native plan hash')
    value=read_local(plan)
    if any(digest(Path(p).read_bytes())!=sha for p,sha in value['inputPins'].items()):raise RegistryError('native plan inputs changed; review again')
    with tempfile.TemporaryDirectory(prefix='capreg-codex-review-') as t:
        check=Path(t).resolve()/'plan.json'
        preview(value['config'],value['configs'],value['profile'],value['sdk'],value['node'],value['python'],value['state'],check,value['replaceOwned'])
        if read_local(check)!=value:raise RegistryError('native plan is not the exact derived registry change')
    return install(value['config'],value['configs'],value['profile'],value['sdk'],value['node'],value['python'],identity,backup,value['beforeSha256'],value['state'],value['replaceOwned'])


def _install(config,configs,profile,sdk,node,python,identity,backup,expected,state=None,replace_owned=False):
    config,raw,data=_source(config)
    if digest(raw)!=expected:raise RegistryError('native config baseline changed; inspect before retry')
    source_hashes={str(Path(p).expanduser().resolve()):digest(Path(p).expanduser().read_bytes()) for p in configs}
    entry=server_entry(configs,profile,sdk,node,python,state) if state is not None else server_entry(configs,profile,sdk,node,python)
    servers=data.get('mcp_servers',{})
    if NAME in servers and servers[NAME]==entry:
        return {'changed':False,'configSha256':digest(raw),'existingSettingsPreserved':True}
    if NAME in servers and (not replace_owned or state is None or not owned_entry(servers[NAME])):
        raise RegistryError('existing registry namespace differs; explicit recognized-owner replacement required')
    if any(k!=NAME and isinstance(v,dict) and v.get('command')==entry['command'] and v.get('args')==entry['args'] for k,v in servers.items()):
        raise RegistryError('same registry server already registered under another name')
    candidate=replace_entry(raw,data,entry)
    backup=_outside_git(backup)
    if backup.is_relative_to(config.parent) or backup.is_relative_to(Path.home()/'.codex') or backup.exists():raise RegistryError('new recovery directory outside native setup required')
    recipient=identity_recipient(identity)
    encrypted=subprocess.run([_binary('age'),'--encrypt','--recipient',recipient],input=raw,capture_output=True,timeout=30)
    if encrypted.returncode or not encrypted.stdout.startswith(b'age-encryption.org/v1\n'):raise RegistryError('recovery encryption failed')
    verified=subprocess.run([_binary('age'),'--decrypt','--identity',str(Path(identity).expanduser())],input=encrypted.stdout,capture_output=True,timeout=30)
    if verified.returncode or verified.stdout!=raw:raise RegistryError('recovery verification failed')
    backup.mkdir(mode=0o700)
    _new_bytes(backup/'config-before.age',encrypted.stdout)
    receipt={'schemaVersion':1,'config':str(config.resolve()),'beforeSha256':digest(raw),'afterSha256':digest(candidate),
             'entry':entry,'sourceHashes':source_hashes,'encryptedRecovery':'config-before.age',
             'existingMcpServers':sorted(servers),'modelProviderSettingsChanged':False,'credentialChanges':False}
    _new_bytes(backup/'receipt.json',canonical(receipt).encode())
    if any(digest(Path(p).read_bytes())!=sha for p,sha in source_hashes.items()):raise RegistryError('registry source changed before installation')
    _replace(config,expected,candidate)
    return {'changed':True,'beforeSha256':digest(raw),'afterSha256':digest(candidate),'backupDirectory':str(backup),
            'existingSettingsPreserved':True,'existingMcpServers':sorted(servers),'enabledTools':entry['enabled_tools'],
            'modelProviderSettingsChanged':False,'credentialChanges':False}


def _rollback(config,backup,identity):
    config,current,_=_source(config);backup=_outside_git(backup)
    receipt=json.loads((backup/'receipt.json').read_text())
    if receipt.get('schemaVersion')!=1 or receipt.get('config')!=str(config.resolve()):raise RegistryError('recovery belongs to different native config')
    if digest(current)!=receipt['afterSha256']:raise RegistryError('native config changed after install; rollback must not overwrite user changes')
    identity_recipient(identity)
    encrypted=(backup/'config-before.age').read_bytes()
    if len(encrypted)>3_000_000 or not encrypted.startswith(b'age-encryption.org/v1\n'):raise RegistryError('bounded encrypted recovery required')
    result=subprocess.run([_binary('age'),'--decrypt','--identity',str(Path(identity).expanduser())],input=encrypted,capture_output=True,timeout=30)
    if result.returncode or digest(result.stdout)!=receipt['beforeSha256']:raise RegistryError('recovery authentication/hash failed')
    tomllib.loads(result.stdout.decode())
    _replace(config,receipt['afterSha256'],result.stdout)
    return {'restored':True,'configSha256':digest(result.stdout),'recoveryRetained':True}


def _lock_path(config):
    root=_outside_git(Path.home()/'.local/share/capability-registry/locks')
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not root.is_dir() or root.stat().st_mode&0o077:raise RegistryError('private native integration lock directory required')
    name=digest(str(Path(config).expanduser().resolve()).encode())
    return root/('codex-'+name+'.lock')


@contextmanager
def _native_lock(config):
    path=_lock_path(config)
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_mode&0o077:
            raise RegistryError('private regular integration lock required')
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RegistryError('another native integration operation is active; retry after it completes') from None
        yield
    finally:os.close(fd)


def install(config,configs,profile,sdk,node,python,identity,backup,expected,state=None,replace_owned=False):
    with _native_lock(config):return _install(config,configs,profile,sdk,node,python,identity,backup,expected,state,replace_owned)


def rollback(config,backup,identity):
    with _native_lock(config):return _rollback(config,backup,identity)
