"""Bounded native V2 server probe. Only use a caller-owned disposable environment."""
import base64,contextlib,json,os,re,secrets,selectors,signal,subprocess,time,urllib.parse,urllib.request
@contextlib.contextmanager
def server(binary,workspace,env):
    env=dict(env);password=secrets.token_hex(24);env['OPENCODE_SERVER_PASSWORD']=password
    p=subprocess.Popen([str(binary),'serve','--hostname','127.0.0.1','--port','0'],cwd=workspace,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    selector=selectors.DefaultSelector();selector.register(p.stdout,selectors.EVENT_READ);selector.register(p.stderr,selectors.EVENT_READ)
    try:
        deadline=time.monotonic()+12;raw=b'';match=None
        while time.monotonic()<deadline and not match:
            for key,_ in selector.select(.1):
                chunk=os.read(key.fileobj.fileno(),8192)
                if not chunk:selector.unregister(key.fileobj);continue
                raw+=chunk
                if len(raw)>131072:raise RuntimeError('bounded private server startup exceeded')
                match=re.search(rb'http://127\.0\.0\.1:(\d+)',raw)
        if not match:raise RuntimeError('private server startup failed; diagnostics suppressed')
        url='http://127.0.0.1:'+match[1].decode();headers={'Authorization':'Basic '+base64.b64encode(('opencode:'+password).encode()).decode()}
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def request(route):
            path=route+'?'+urllib.parse.urlencode({'location[directory]':str(workspace)})
            with opener.open(urllib.request.Request(url+path,headers=headers),timeout=3) as r:
                raw=r.read(262145)
                if len(raw)>262144:raise RuntimeError('bounded private API response exceeded')
                return json.loads(raw)
        yield request,url,env
    finally:
        selector.close()
        if p.poll() is None:
            os.killpg(p.pid,signal.SIGTERM)
            try:p.communicate(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.communicate()

def wait_connected(request,name,seconds=10):
    deadline=time.monotonic()+seconds;observations=0;initial_empty=False
    while time.monotonic()<deadline:
        d=request('/api/mcp');rows=d.get('data',[]);observations+=1
        if observations==1:initial_empty=not rows
        if any(r.get('name')==name and r.get('status',{}).get('status')=='connected' for r in rows):
            return {'connected':True,'observations':observations,'initialSnapshotEmpty':initial_empty}
        time.sleep(.1)
    raise RuntimeError('reviewed native MCP did not connect within bound')
