"""Scoped native MCP interop. No hidden installer interception or inference edits."""
import hashlib,json,os,re,tempfile,tomllib
from pathlib import Path
from .core import RegistryError,canonical
from .managed import local_path
from .operations import digest
KINDS=('paperclip-v1','opencode-v1','opencode-v2','codex','claude','pi','hermes')
NAME='capability_registry'
MATRIX={
 'paperclip-v1':{'version':'legacy opencode_local + reviewed OpenCode V1','surface':'harness OpenCode JSON config','hook':'scoped watcher; no agent-wide installer hook'},
 'opencode-v1':{'version':'1.19.5 qualified','surface':'OpenCode V1 JSON config; native add is interactive','hook':'scoped watcher'},
 'opencode-v2':{'version':'2.3.2 qualified','surface':'2.3.2 native mcp add; removals use native mcp.servers config editing','hook':'scoped watcher'},
 'codex':{'version':'0.169.0 observed','surface':'codex mcp add/remove/list; config.toml','hook':'scoped watcher'},
 'claude':{'version':'2.1.286 observed','surface':'claude mcp add-json/remove; project .mcp.json','hook':'scoped watcher; not a claimed installer event'},
 'pi':{'version':'1.6.0 native installer and config qualified','surface':'pi mcp add/remove when supported; mcp.json','hook':'scoped watcher; no native installer event claimed'},
 'hermes':{'version':'1.0.0 observed','surface':'explicit config.yaml; native hermes mcp add/remove/list/get/test/enable/disable','hook':'scoped watcher; no native installer event claimed'}
}
def kind(value):
    if value not in KINDS:raise RegistryError('unsupported or unqualified harness integration')
    return value

def path_keys(value):
    return ['mcp','servers'] if value=='opencode-v2' else ['mcp'] if value in ('opencode-v1','paperclip-v1') else ['mcp_servers'] if value in ('codex','hermes') else ['mcpServers']

def json_clean(text, trailing=True):
    # Replace comments with spaces, keeping offsets for surgical native edits.
    chars=list(text);quoted=False;escape=False;i=0
    while i<len(text):
        c=text[i]
        if quoted:
            if escape:escape=False
            elif c=='\\':escape=True
            elif c=='"':quoted=False
            i+=1;continue
        if c=='"':quoted=True;i+=1;continue
        if text[i:i+2]=='//':
            j=text.find('\n',i)
            if j<0:j=len(text)
            for k in range(i,j):chars[k]=' '
            i=j;continue
        if text[i:i+2]=='/*':
            j=text.find('*/',i+2)
            if j<0:raise RegistryError('incomplete native config comment')
            for k in range(i,j+2):
                if chars[k] not in ('\n','\r'):chars[k]=' '
            i=j+2;continue
        i+=1
    cleaned=''.join(chars)
    if trailing:
        quoted=False;escape=False
        for i,c in enumerate(cleaned):
            if quoted:
                if escape:escape=False
                elif c=='\\':escape=True
                elif c=='"':quoted=False
            elif c=='"':quoted=True
            elif c==',':
                j=i+1
                while j<len(cleaned) and cleaned[j].isspace():j+=1
                if j<len(cleaned) and cleaned[j] in '}]':chars[i]=' '
    return ''.join(chars)

def json_load(raw):
    def pairs(items):
        result={}
        for k,v in items:
            if k in result:raise RegistryError('duplicate native config keys refused')
            result[k]=v
        return result
    return json.loads(json_clean(raw.decode()),object_pairs_hook=pairs)

def parse(raw,value):
    if len(raw)>1000000:raise RegistryError('native config exceeds bounded scope')
    if value=='hermes':
        from .hermes_yaml import parse_servers
        return parse_servers(raw)
    try:d=tomllib.loads(raw.decode()) if value=='codex' else json_load(raw)
    except (ValueError,UnicodeError):raise RegistryError('incomplete or unsupported config; preserve previous observations') from None
    current=d
    for key in path_keys(value):
        if not isinstance(current,dict):raise RegistryError('native MCP section is not an object')
        current=current.get(key,{})
    if not isinstance(current,dict) or len(current)>100:raise RegistryError('bounded native MCP object required')
    if any(not isinstance(v,dict) for v in current.values()):raise RegistryError('incomplete native server entry')
    return current

def source(path):
    p=Path(path).expanduser()
    # Explicit configuration locations only, not directories/auth stores.
    from .importers import checked_path
    checked_path(p)
    if not p.is_absolute() or any(x.is_symlink() for x in (p,*p.parents)):
        raise RegistryError('absolute nonsymlink native config file required')
    if not p.is_file():raise RegistryError('existing explicit native config file required')
    raw=p.read_bytes()
    if len(raw)>1000000:raise RegistryError('bounded config file required')
    return p,raw

def facade(configs,profile,sdk,ledger=None,proposal_queue=None):
    from .runtime import mcp_command
    command=mcp_command(configs,profile,sdk)
    result={'command':command[0],'args':command[1:]}
    if ledger:result['env']={'CAPREG_MACHINE_STATE':str(local_path(ledger)),'CAPREG_READ_ONLY_CEILING':'1'}
    if proposal_queue:result.setdefault('env',{})['CAPREG_PROPOSAL_DIR']=str(local_path(proposal_queue))
    return result

def native_entry(value,entry):
    if value in ('opencode-v1','paperclip-v1','opencode-v2'):
        out={'type':'local','command':[entry['command'],*entry['args']]}
        if entry.get('env'):out['environment']=entry['env']
        if value=='opencode-v2':out['codemode']=False
        else:out['enabled']=True
        return out
    if value=='pi':return {**entry,'exposure':'direct'}
    return entry

def _object(text,start):
    decoder=json.JSONDecoder();i=start+1;found={}
    while True:
        while i<len(text) and text[i].isspace():i+=1
        if text[i]=='}':return found,i
        key,end=decoder.raw_decode(text,i)
        if not isinstance(key,str):raise RegistryError('native config object key required')
        i=end
        while text[i].isspace():i+=1
        if text[i]!=':':raise RegistryError('native config colon required')
        i+=1
        while text[i].isspace():i+=1
        value,end=decoder.raw_decode(text,i)
        if key in found:raise RegistryError('duplicate native MCP keys refused')
        found[key]=(i,end,value);i=end
        while text[i].isspace():i+=1
        if text[i]==',':i+=1;continue
        if text[i]=='}':return found,i
        raise RegistryError('native config delimiter required')

def json_add(raw,keys,entry):
    original=raw.decode();text=json_clean(original)
    comments_only=json_clean(original,trailing=False)
    def add(start,remaining):
        rows,end=_object(text,start);key=remaining[0]
        if key in rows:
            left,right,value=rows[key]
            if len(remaining)==1:raise RegistryError('existing registry namespace; never overwrite')
            if not isinstance(value,dict):raise RegistryError('native MCP parent is not an object')
            return add(left,remaining[1:])
        value=entry
        for rest in reversed(remaining[1:]):value={rest:value}
        has_separator=bool(rows) and ',' in comments_only[max(v[1] for v in rows.values()):end]
        insertion=(',' if rows and not has_separator else '')+json.dumps(key)+':'+json.dumps(value,separators=(',',':'),sort_keys=True)
        return original[:end]+insertion+original[end:]
    start=len(text)-len(text.lstrip())
    if not text[start:].startswith('{'):raise RegistryError('native JSON root object required')
    return add(start,keys).encode()

def proposed_bytes(raw,value,entry):
    servers=parse(raw,value)
    if NAME in servers:
        if servers[NAME]==entry:return raw
        raise RegistryError('existing native registry namespace conflicts')
    if value=='codex':
        from .codexinstall import toml_value
        block='\n[mcp_servers.capability_registry]\n'+''.join(k+' = '+toml_value(v)+'\n' for k,v in sorted(entry.items()))
        return raw+block.encode()
    if value=='hermes':
        from .hermes_yaml import add_server
        return add_server(raw,entry)
    return json_add(raw,[*path_keys(value),NAME],entry)

def profile_scope(value,configs,profile):
    from .core import load,resolve
    expected='opencode' if value.startswith('opencode-') else 'paperclip' if value=='paperclip-v1' else value
    doc=resolve([load(p) for p in configs])
    if doc.get('profiles',{}).get(profile,{}).get('harness')!=expected:
        raise RegistryError('native export profile must match the actual target harness')
    return doc

def plan(config,value,configs,profile,sdk,ledger,out,proposal_queue=None):
    kind(value);profile_scope(value,configs,profile);p,raw=source(config);entry=native_entry(value,facade(configs,profile,sdk,ledger,proposal_queue))
    after=proposed_bytes(raw,value,entry)
    # Every unrelated setting must survive semantically AND bytewise outside one insertion.
    start=0
    while start<min(len(raw),len(after)) and raw[start]==after[start]:start+=1
    tail=0
    while tail<min(len(raw)-start,len(after)-start) and raw[-1-tail]==after[-1-tail]:tail+=1
    old=raw[start:len(raw)-tail if tail else len(raw)]
    new=after[start:len(after)-tail if tail else len(after)]
    if old:raise RegistryError('interop supports additive writes only; existing values stay untouched')
    if parse(after,value).get(NAME)!=entry:raise RegistryError('native config preservation check failed')
    data={'schemaVersion':1,'harness':value,'config':str(p),'beforeSha256':hashlib.sha256(raw).hexdigest(),
          'afterSha256':hashlib.sha256(after).hexdigest(),'offset':start,'insert':new.decode(),'entry':entry,
          'configs':[str(Path(x).resolve()) for x in configs],'profile':profile,'sdk':str(Path(sdk).resolve()),'ledger':str(local_path(ledger)) if ledger else None,'proposalQueue':str(local_path(proposal_queue)) if proposal_queue else None,
          'inputPins':{str(Path(x).resolve()):digest(x) for x in configs},'inferenceChanged':False,'activationGranted':False}
    target=local_path(out)
    if target.exists():raise RegistryError('new interop plan path required')
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700);target.write_text(canonical(data));target.chmod(0o600)
    return {'plan':str(target),'planSha256':digest(target),'changed':raw!=after,'surface':MATRIX[value]}

def replace(p,raw,after):
    # No raw full-config backup is stored: inverse insertion is sufficient and contains no native secrets.
    fd,name=tempfile.mkstemp(prefix='.capreg-native-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),p.stat().st_mode&0o777);f.write(after);f.flush();os.fsync(f.fileno())
        if p.is_symlink() or p.read_bytes()!=raw:raise RegistryError('concurrent native edit; no overwrite')
        os.replace(name,p)
    finally:
        if os.path.exists(name):os.unlink(name)

def apply(plan_path,expected,receipt,watch_state=None):
    if digest(plan_path)!=expected:raise RegistryError('review exact native interop plan hash')
    d=json.loads(local_path(plan_path).read_text());kind(d['harness']);p,raw=source(d['config'])
    if hashlib.sha256(raw).hexdigest()!=d['beforeSha256'] or any(digest(x)!=v for x,v in d['inputPins'].items()):
        raise RegistryError('native config or registry changed after preview')
    profile_scope(d['harness'],d['configs'],d['profile'])
    entry=d['entry']
    if entry!=native_entry(d['harness'],facade(d['configs'],d['profile'],d['sdk'],d.get('ledger'),d.get('proposalQueue'))):
        raise RegistryError('plan does not match regenerated registry facade')
    # Re-derive insertion; a caller-edited plan cannot inject unknown settings.
    if set(entry)-{'command','args','env','type','environment','enabled','codemode','exposure'}:
        raise RegistryError('only registry stdio facade may be exported')
    command=entry.get('command')
    argv=command if isinstance(command,list) else [command,*entry.get('args',[])]
    if len(argv)<3 or Path(argv[1]).resolve()!=Path(__file__).with_name('mcp_server.mjs').resolve():
        raise RegistryError('export must launch this registry facade')
    after=proposed_bytes(raw,d['harness'],entry)
    if (hashlib.sha256(after).hexdigest()!=d['afterSha256'] or
        after!=raw[:d['offset']]+d['insert'].encode()+raw[d['offset']:]):
        raise RegistryError('interop plan is not the exact derived additive change')
    recovery=local_path(receipt)
    if recovery.exists():raise RegistryError('new inverse-patch receipt required')
    recovery.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    recovery.write_text(canonical(d));recovery.chmod(0o600)
    if watch_state:
        from .watch import expect_origin
        expect_origin(watch_state,p,d['afterSha256'])
    replace(p,raw,after)
    return {'changed':raw!=after,'receipt':str(recovery),'receiptSha256':digest(recovery),'activationGranted':False,'inferenceChanged':False}

def rollback(receipt,expected,watch_state=None):
    if digest(receipt)!=expected:raise RegistryError('review exact inverse-patch receipt')
    d=json.loads(local_path(receipt).read_text());p,raw=source(d['config'])
    if hashlib.sha256(raw).hexdigest()!=d['afterSha256']:raise RegistryError('native edit since installation; rollback refused')
    at=d['offset'];insert=d['insert'].encode()
    if raw[at:at+len(insert)]!=insert:raise RegistryError('inverse patch mismatch')
    after=raw[:at]+raw[at+len(insert):]
    if hashlib.sha256(after).hexdigest()!=d['beforeSha256']:raise RegistryError('inverse patch mismatch')
    if watch_state:
        from .watch import expect_origin
        expect_origin(watch_state,p,d['beforeSha256'])
    replace(p,raw,after)
    return {'rolledBack':True,'inferenceChanged':False,'activationGranted':False}

def observed(raw,value):
    servers=parse(raw,value);result={}
    for name,entry in servers.items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,50}',name):raise RegistryError('safe native MCP names required')
        if name==NAME:continue  # Our facade is never re-imported as an upstream capability.
        command=entry.get('command');url=entry.get('url')
        if url is not None and (not isinstance(url,str) or not url.startswith(('https://','http://'))):
            raise RegistryError('incomplete native remote definition')
        if command is not None and not ((isinstance(command,str) and command) or (isinstance(command,list) and command and all(isinstance(a,str) for a in command))):
            raise RegistryError('incomplete native local definition')
        if not command and not url and not (entry.get('enabled') is False or entry.get('disabled') is True):
            raise RegistryError('incomplete native server definition')
        # Hash raw entry locally to detect credentials/config changes, never persist its values.
        result[name]={'sha256':hashlib.sha256(canonical(entry).encode()).hexdigest(),
                      'transport':'remote' if 'url' in entry else 'local',
                      'enabled':entry.get('enabled',True) is not False and entry.get('disabled',False) is not True}
    return result
