"""Operator-approved host-local Streamable HTTP. No DNS, proxy, redirects or auth."""
import hashlib,json,os,re,time,urllib.request,urllib.error
from urllib.parse import urlsplit
from .core import RegistryError,canonical
VERSIONS=('2025-03-26','2025-06-18')
MAX_BYTES=2097152

def endpoint(value):
    try:
        p=urlsplit(value)
        if (p.scheme!='http' or p.hostname not in ('127.0.0.1','::1') or
            p.username or p.password or p.query or p.fragment or p.path!='/mcp' or
            not p.port or value!=('http://'+('['+p.hostname+']' if ':' in p.hostname else p.hostname)+':'+str(p.port)+'/mcp')):
            raise ValueError()
        return value
    except (ValueError,TypeError,AttributeError):
        raise RegistryError('exact literal loopback HTTP /mcp endpoint required') from None

def contract(value):
    if not isinstance(value,dict) or set(value)!={'protocolVersion','serverVersion','tools'}:
        raise RegistryError('exact reviewed protocol version and tool contract required')
    if value['protocolVersion'] not in VERSIONS or not isinstance(value['serverVersion'],str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',value['serverVersion']):
        raise RegistryError('unsupported reviewed protocol/server version')
    tools=value['tools']
    if not isinstance(tools,list) or not 1<=len(tools)<=100:raise RegistryError('bounded expected tool schemas required')
    names=[]
    for t in tools:
        if (not isinstance(t,dict) or set(t)!={'name','inputSchema','annotations'} or
            not isinstance(t['name'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,59}',t['name']) or
            not isinstance(t['annotations'],dict) or not isinstance(t['inputSchema'],dict) or
            t['inputSchema'].get('type')!='object'):
            raise RegistryError('exact bounded tool schema contract required')
        if set(t['annotations'])-{'readOnlyHint','destructiveHint','idempotentHint','openWorldHint','title'} or any(type(v) is not bool for k,v in t['annotations'].items() if k!='title') or ('title' in t['annotations'] and (not isinstance(t['annotations']['title'],str) or len(t['annotations']['title'])>200)):
            raise RegistryError('invalid tool annotations')
        names.append(t['name'])
    if len(set(names))!=len(names) or len(canonical(value))>MAX_BYTES:raise RegistryError('invalid expected tool contract')
    return value

def contract_hash(value):
    return hashlib.sha256(canonical(contract(value)).encode()).hexdigest()

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

class Session:
    def __init__(self,url,expected=None,protocol='2025-06-18'):
        if protocol not in VERSIONS:raise RegistryError('unsupported local protocol revision')
        self.url=endpoint(url);self.expected=contract(expected) if expected is not None else {'protocolVersion':protocol};self.session=None;self.counter=0;self.deadline=time.monotonic()+8
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def post(self,method,params=None,notification=False):
        self.counter+=1
        msg={'jsonrpc':'2.0','method':method}
        if params is not None:msg['params']=params
        if not notification:msg['id']=self.counter
        headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream',
                 'MCP-Protocol-Version':self.expected['protocolVersion']}
        if self.session:headers['Mcp-Session-Id']=self.session
        request=urllib.request.Request(self.url,data=json.dumps(msg).encode(),headers=headers,method='POST')
        try:
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise ValueError()
            with self.opener.open(request,timeout=min(2,remaining)) as r:
                if notification:
                    if r.status not in (202,204):raise ValueError()
                    return {}
                sid=r.headers.get('Mcp-Session-Id')
                if sid:
                    if len(sid)>256 or re.search(r'[\r\n]',sid):raise ValueError()
                    self.session=sid
                content_type=r.headers.get('Content-Type','').split(';')[0].strip()
                if content_type not in ('application/json','text/event-stream'):raise ValueError()
                raw=b'';buffer=b'';values=[];data=[]
                while True:
                    if time.monotonic()>self.deadline:raise ValueError()
                    chunk=r.read1(8192)
                    raw+=chunk
                    if len(raw)>MAX_BYTES:raise ValueError()
                    if content_type=='application/json':
                        if not chunk:
                            values=[json.loads(raw)];break
                    else:
                        buffer+=chunk
                        while b'\n' in buffer:
                            line,buffer=buffer.split(b'\n',1)
                            if line.startswith(b'data:'):data.append(line[5:].strip())
                            if not line.strip() and data:
                                payload=b'\n'.join(data);data=[]
                                if not payload.strip():continue # SSE priming frame, not a JSON-RPC message
                                v=json.loads(payload)
                                if v.get('id')==msg['id']:values.append(v);break
                        if values or not chunk:break
                hits=[v for v in values if isinstance(v,dict) and v.get('id')==msg['id'] and v.get('jsonrpc')=='2.0']
                if len(hits)!=1 or 'error' in hits[0] or not isinstance(hits[0].get('result'),dict):raise ValueError()
                return hits[0]['result']
        except Exception as error:
            if isinstance(error,urllib.error.HTTPError):error.close()
            raise RegistryError('local MCP unavailable or protocol mismatch; response and session suppressed') from None
    def discover(self):
        init=self.post('initialize',{'protocolVersion':self.expected['protocolVersion'],'capabilities':{},'clientInfo':{'name':'capreg-local-review','version':'0.14.0'}})
        if init.get('protocolVersion')!=self.expected['protocolVersion'] or not isinstance(init.get('capabilities',{}).get('tools'),dict):
            raise RegistryError('reviewed protocol contract mismatched')
        version=init.get('serverInfo',{}).get('version')
        self.post('notifications/initialized',notification=True)
        tools=[];cursor=None;seen=set()
        for _ in range(4):
            result=self.post('tools/list',{'cursor':cursor} if cursor else {})
            rows=result.get('tools')
            if not isinstance(rows,list) or len(rows)>100:raise RegistryError('invalid bounded tool catalog')
            tools.extend(rows);cursor=result.get('nextCursor')
            if not cursor:break
            if not isinstance(cursor,str) or cursor in seen or len(cursor)>256:raise RegistryError('invalid tool pagination')
            seen.add(cursor)
        if cursor:raise RegistryError('incomplete tool discovery')
        projected=[{'name':t.get('name'),'inputSchema':t.get('inputSchema'),'annotations':t.get('annotations') or {}} for t in tools if isinstance(t,dict)]
        if len(projected)!=len(tools):raise RegistryError('invalid tool catalog')
        return contract({'protocolVersion':self.expected['protocolVersion'],'serverVersion':version,'tools':projected})
    def verify(self):
        found=self.discover()
        if (found['serverVersion']!=self.expected['serverVersion'] or
            sorted(found['tools'],key=lambda x:x['name'])!=sorted(self.expected['tools'],key=lambda x:x['name'])):
            raise RegistryError('server version, tool set or schemas changed; local re-review required')
        return {'protocolVersion':self.expected['protocolVersion'],'toolCount':len(found['tools']),'verified':True}
    def close(self):
        # No session URLs or IDs are stored. Servers may not implement DELETE.
        if self.session:
            try:
                req=urllib.request.Request(self.url,method='DELETE',headers={'Mcp-Session-Id':self.session,'MCP-Protocol-Version':self.expected['protocolVersion']})
                self.opener.open(req,timeout=1).close()
            except Exception:pass
        self.session=None

def selected_tools(expected,names,read_only_reviewed=False):
    contract(expected)
    if not isinstance(names,list) or not names or len(names)>30 or not all(isinstance(n,str) for n in names) or len(set(names))!=len(names):raise RegistryError('explicit bounded selected tools required')
    available={t['name']:t for t in expected['tools']}
    if any(name not in available for name in names):raise RegistryError('selected tool missing from reviewed contract')
    for name in names:
        hints=available[name]['annotations']
        if hints.get('readOnlyHint') is False or hints.get('destructiveHint') is True:
            raise RegistryError('explicitly mutating tools cannot enter the read-only local facade')
        if hints.get('readOnlyHint') is not True and not read_only_reviewed:
            raise RegistryError('independent explicit read-only review required when hints are missing')
    return [available[name] for name in names]

def inspect(doc,ident,protocol,out):
    from .managed import local_path
    from .operations import digest
    entry=doc['capabilities'][ident]
    if entry.get('runtimeScope')!='host-local' or entry.get('command') or entry.get('secretRefs'):raise RegistryError('explicit unauthenticated machine-local binding required')
    target=local_path(out)
    if target.exists():raise RegistryError('new local contract snapshot required')
    session=Session(entry.get('url'),protocol=protocol)
    try:value=session.discover()
    finally:session.close()
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with open(target,'x',opener=lambda p,flags:os.open(p,flags,0o600)) as f:f.write(canonical(value))
    target.chmod(0o600)
    return {'id':ident,'contract':str(target),'contractSha256':contract_hash(value),'fileSha256':digest(target),
            'toolCount':len(value['tools']),'activated':False,'toolsCalled':0}

def select(paths,target,ident,expected,expected_contract_sha,names,expected_target):
    from .core import load,resolve
    from .managed import local_path,fingerprint
    from .operations import atomic_json
    target=local_path(target)
    if str(target) not in [str(__import__('pathlib').Path(p).resolve()) for p in paths]:raise RegistryError('explicit machine layer input required')
    layer=load(target)
    if layer['layer']!='machine' or contract_hash(expected)!=expected_contract_sha:raise RegistryError('review exact local contract and machine layer')
    # Selection is not a read-only attestation or activation; destructive hints are still rejected.
    selected_tools(expected,names,True)
    layer['capabilities'].setdefault(ident,{})['tools']=list(names);layer['capabilities'][ident]['readOnly']=True
    doc=resolve([layer if __import__('pathlib').Path(p).resolve()==target else load(p) for p in paths])
    entry=doc['capabilities'][ident]
    if entry.get('runtimeScope')!='host-local':raise RegistryError('host-local metadata required')
    endpoint(entry.get('url'))
    result=atomic_json(target,layer,expected_target)
    return {**result,'entrySha256':fingerprint(entry),'selectedTools':names,'activated':False}


def check(entry,receipt):
    activation=(receipt or {}).get('localHttp')
    if (entry.get('runtimeScope')!='host-local' or not activation or
        activation.get('contractSha256')!=contract_hash(activation.get('contract')) or
        not set(entry.get('tools',[]))<=set(t['name'] for t in activation['contract']['tools'])):
        raise RegistryError('separate reviewed local HTTP activation required')
    selected_tools(activation['contract'],entry.get('tools',[]),activation.get('readOnlyReviewed',False))
    s=Session(entry.get('url'),activation['contract'])
    try:return s.verify()
    finally:s.close()

def activate(doc,state,ident,url,expected_contract,expected_contract_sha,owner,clients,expected_entry,artifacts,read_only_reviewed=False):
    from .managed import machine_state,installed_files,fingerprint
    from .operations import digest,atomic_json
    from copy import deepcopy
    previous=digest(state);ledger=machine_state(state);e=doc['capabilities'][ident];endpoint(url);contract(expected_contract)
    if (e.get('runtimeScope')!='host-local' or e.get('url')!=url or
        fingerprint(e)!=expected_entry or contract_hash(expected_contract)!=expected_contract_sha or
        not owner.strip() or not artifacts or e.get('secretRefs') or e.get('command') or
        e.get('kind') not in ('mcp','connector') or e.get('omissions') or e.get('readOnly') is not True or
        not set(e.get('tools',[]))<=set(t['name'] for t in expected_contract['tools'])):
        raise RegistryError('review exact local binding, artifacts, owner and tool contract before activation')
    selected_tools(expected_contract,e.get('tools',[]),read_only_reviewed)
    from .managed import CLIENTS
    if not clients or not set(clients)<=set(CLIENTS):raise RegistryError('explicit clients required')
    if ledger['approvals'].get(ident,{}).get('owner',owner)!=owner:raise RegistryError('local ownership conflict')
    files=installed_files(e,artifacts)
    if not files:raise RegistryError('local reviewed installed provenance required')
    s=Session(url,expected_contract)
    try:proof=s.verify()
    finally:s.close()
    receipt={'entrySha256':expected_entry,'files':files,'clients':sorted(set(clients)),'owner':owner,
             'provenanceSha256':fingerprint(e['provenance']),'method':'reviewed-host-local-streamable-http',
             'enabled':True,'localHttp':{'contract':deepcopy(expected_contract),'contractSha256':expected_contract_sha,'readOnlyReviewed':bool(read_only_reviewed)}}
    ledger['approvals'][ident]=receipt
    result=atomic_json(state,ledger,previous)
    return {**result,'activation':'machine-local-only','protocolVerified':proof['verified'],'toolCount':proof['toolCount']}

def dispatch(entry,receipt,operation,tool=None,arguments=None):
    from .managed import fingerprint
    if receipt.get('enabled') is not True or receipt.get('entrySha256')!=fingerprint(entry):
        raise RegistryError('local activation revoked or changed')
    s=Session(entry['url'],receipt['localHttp']['contract'])
    try:
        s.verify()
        if operation=='list':return {'tools':selected_tools(receipt['localHttp']['contract'],entry['tools'],receipt['localHttp'].get('readOnlyReviewed',False))}
        if tool not in entry['tools']:raise RegistryError('tool outside reviewed allowlist')
        return s.post('tools/call',{'name':tool,'arguments':arguments or {}})
    finally:s.close()


def bind(doc,ident,url,expected,out):
    from .managed import fingerprint,local_path
    e=doc['capabilities'][ident];endpoint(url)
    if e.get('runtimeScope')!='host-local' or e.get('kind') not in ('mcp','connector') or fingerprint(e)!=expected:
        raise RegistryError('review exact shared host-local entry before binding')
    target=local_path(out)
    if target.exists():raise RegistryError('new machine binding file required')
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    target.write_text(canonical({'schemaVersion':1,'layer':'machine','capabilities':{ident:{'url':url,'readOnly':True}}}));target.chmod(0o600)
    return {'binding':str(target),'machineApproved':False,'activated':False}
