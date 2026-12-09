"""Explicit synthetic native acceptance; models only from a supplied local operator file."""
import argparse,json,os,pathlib,selectors,signal,subprocess,sys,threading,time,urllib.request
ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from capreg.core import canonical,load,resolve
from capreg.managed import local_path,initialize,fingerprint,revoke
from capreg.local_http import activate,bind,contract_hash
from capreg import interop,fixture_http
from examples.native_management_probe import server,wait_connected

def native_calls(events,args):
    calls=[]
    for e in events:
        if e.get('type')=='tool_use':
            part=e.get('part',{});s=part.get('state',{});calls.append({'name':part.get('tool'),'inputMatches':s.get('input')==args,'marker':'CAPREG_LOCAL_FIXTURE_OK' in str(s.get('output','')),'error':bool(s.get('error')) or '"isError":true' in str(s.get('output','')).replace(' ','')})
        if e.get('type')=='tool_execution_end':
            r=e.get('result',{});calls.append({'name':e.get('toolName'),'inputMatches':any(start.get('type')=='tool_execution_start' and start.get('toolCallId')==e.get('toolCallId') and start.get('args')==args for start in events),'marker':'CAPREG_LOCAL_FIXTURE_OK' in json.dumps(r),'error':bool(r.get('isError')) or '"isError":true' in json.dumps(r).replace(' ','')})
    return calls

def turn(command,cwd,env,tool,args):
    prompt='Call only '+tool+' exactly once with arguments '+json.dumps(args)+'. Report the actual result briefly then stop. No other task or tool. Synthetic read-only acceptance.'
    p=subprocess.Popen([*map(str,command),prompt],cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    sel=selectors.DefaultSelector();sel.register(p.stdout,selectors.EVENT_READ,'out');sel.register(p.stderr,selectors.EVENT_READ,'err')
    buf=b'';events=[];total=0;deadline=time.monotonic()+90;bounded=False
    try:
        while sel.get_map():
            if time.monotonic()>deadline:bounded=True;break
            for k,_ in sel.select(.1):
                chunk=os.read(k.fileobj.fileno(),8192)
                if not chunk:sel.unregister(k.fileobj);continue
                total+=len(chunk)
                if total>1000000:bounded=True;break
                if k.data=='out':
                    buf+=chunk
                    while b'\n' in buf:
                        line,buf=buf.split(b'\n',1)
                        try:events.append(json.loads(line))
                        except ValueError:pass
            if bounded or sum(e.get('type') in ('step_start','turn_start') for e in events)>3:bounded=True;break
        calls=native_calls(events,args)
        if not bounded:p.wait(timeout=3)
        finished=any(e.get('type') in ('step_finish','agent_end') for e in events)
        errors=[key for key in ('API key','ECONNREFUSED','404','400','No tools','Unknown tool') if any(key.lower() in json.dumps(e).lower() for e in events if e.get('type') in ('error','message_end'))]
        return {'exitCode':p.returncode,'finished':finished,'diagnosticClasses':errors,'bounded':bounded,'calls':calls,'expectedSingleCall':len(calls)==1 and calls[0]['name']==tool and calls[0]['inputMatches'],'rawLogsPersisted':False}
    finally:
        sel.close()
        if p.poll() is None:
            os.killpg(p.pid,signal.SIGTERM)
            try:p.communicate(timeout=3)
            except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.communicate()

def qualify(out,v2,pi,sdk,operator=None,harnesses=('opencode','pi')):
    out=local_path(out)
    if out.exists():raise ValueError('new disposable qualification directory required')
    out.mkdir(parents=True,mode=0o700);counts={'reads':0,'initializations':0}
    class Counter(fixture_http.Handler):
        def reply(self,code,value=None,headers=None):
            r=(value or {}).get('result',{})
            if r.get('serverInfo'):counts['initializations']+=1
            if 'CAPREG_LOCAL_FIXTURE_OK' in json.dumps(r):counts['reads']+=1
            return super().reply(code,value,headers)
    fixture=fixture_http.create_server(handler=Counter);thread=threading.Thread(target=fixture.serve_forever,daemon=True);thread.start()
    url='http://127.0.0.1:'+str(fixture.server_port)+'/mcp';ident='mcp.synthetic-editor';shared=ROOT/'examples/managed_catalog.global.json'
    overlay=out/'binding.json';doc=load(shared);bind(doc,ident,url,fingerprint(doc['capabilities'][ident]),overlay);configs=[shared,overlay];doc=resolve([load(x) for x in configs]);contract=json.loads((ROOT/'examples/local_http_contract.json').read_text())
    proof={'verified':False,'sourceCommit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'modelTurns':0,'native':{},'productionEdits':False,'liveWatcherStarted':False};ledgers=[]
    try:
        model=None;base=None
        if operator:
            op=json.loads(pathlib.Path(operator).read_text());model=op['model'];provider,model_id=model.split('/',1);base=op['providers'][provider]['settings']['baseURL']
            def private_fields(v):
                if isinstance(v,dict):return any(str(k).lower() in ('apikey','api_key','authorization','headers','secret','token','password') or private_fields(x) for k,x in v.items())
                return isinstance(v,list) and any(private_fields(x) for x in v)
            if set(op['providers'])!={provider} or private_fields(op) or any(a.get('model',model)!=model for a in op.get('agents',{}).values() if isinstance(a,dict)):
                raise ValueError('single local model overlay without credential fields required')
            if base!='http://127.0.0.1:11434/v1':raise ValueError('only the existing approved Workstation B local test route is allowed')
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(base+'/models',timeout=3) as r:available=json.load(r)
            if not any(m.get('id')==model_id for m in available.get('data',[])):raise ValueError('approved model route unavailable; no alternate route')
        for harness,binary,k in [('opencode',v2,'opencode-v2'),('pi',pi,'pi')]:
            if harness not in harnesses:continue
            folder=out/harness;folder.mkdir(mode=0o700)
            for name in ('home','config','data','cache','state','agent','workspace'):(folder/name).mkdir(mode=0o700)
            env={'PATH':'/opt/homebrew/bin:/usr/bin:/bin','HOME':str(folder/'home'),'PYTHONDONTWRITEBYTECODE':'1','PI_CODING_AGENT_DIR':str(folder/'agent'),'OPENCODE_DISABLE_CLAUDE_CODE':'true',**{key:str(folder/name) for key,name in [('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data'),('XDG_CACHE_HOME','cache'),('XDG_STATE_HOME','state')]}}
            state=folder/'machine.json';initialize(state);ledgers.append(state)
            config=folder/'workspace/opencode.json' if harness=='opencode' else folder/'agent/mcp.json';config.write_text('{"mcp":{"servers":{}},"update":"disable","plugins":[],"snapshots":false,"permissions":[{"action":"*","resource":"*","effect":"deny"},{"action":"capability_registry_upstream_call","resource":"*","effect":"allow"}]}' if harness=='opencode' else '{"mcpServers":{}}')
            plan=folder/'native-plan.json';receipt=folder/'native-receipt.json';interop.plan(config,k,configs,'catalog-'+harness,sdk,state,plan);interop.apply(plan,__import__('capreg.operations',fromlist=['digest']).digest(plan),receipt)
            activate(doc,state,ident,url,contract,contract_hash(contract),'Synthetic native operator',[harness],fingerprint(doc['capabilities'][ident]),[str(ROOT/'capreg/fixture_http.py')])
            row={'readTested':False,'revocationTested':False}
            if harness=='opencode':
                env['OPENCODE_CONFIG_CONTENT']=config.read_text()
                if operator:env['OPENCODE_CONFIG']=str(operator)
                with server(binary,folder/'workspace',env) as (request,server_url,server_env):
                    row['discovery']=wait_connected(request,'capability_registry')
                    r=subprocess.run([str(binary),'--server',server_url,'mcp','list'],cwd=folder/'workspace',env=server_env,capture_output=True,text=True,timeout=10)
                    row['nativeCliConnected']=r.returncode==0 and 'capability_registry' in r.stdout and 'connected' in r.stdout.lower()
                    command=[binary,'--server',server_url,'run','--format','json'];native_env=server_env;tool='capability_registry_upstream_call'
                    if operator:
                        for phase in ('approved','revoked'):
                            if phase=='revoked':revoke(state,ident)
                            before=counts['reads'];result=turn(command,folder/'workspace',native_env,tool,{'id':ident,'tool':'fixture_read','arguments':{}});proof['modelTurns']+=1;result['fixtureReadDelta']=counts['reads']-before;row[phase]=result
                            row['readTested' if phase=='approved' else 'revocationTested']=not result['bounded'] and result['finished'] and result['exitCode']==0 and result['expectedSingleCall'] and result['fixtureReadDelta']==(1 if phase=='approved' else 0) and result['calls'][0]['marker']==(phase=='approved') and result['calls'][0]['error']==(phase=='revoked')
                            if not row['readTested' if phase=='approved' else 'revocationTested']:break
            else:
                r=subprocess.run([str(binary),'mcp','list','--json'],cwd=folder/'workspace',env=env,capture_output=True,text=True,timeout=15);data=json.loads(r.stdout)
                row['nativeCliConnected']=r.returncode==0 and any(s.get('name')=='capability_registry' and s.get('state')=='connected' and 'catalog_search' in s.get('tools',[]) and 'upstream_call' in s.get('tools',[]) for s in data['servers'])
                if operator:
                    models={'providers':{'synthetic-local':{'baseUrl':base,'api':'openai-completions','apiKey':'$CAPREG_SYNTHETIC_NO_AUTH','authHeader':False,'models':[{'id':model_id,'reasoning':False,'contextWindow':32768,'maxTokens':256}]}}};(folder/'agent/models.json').write_text(canonical(models));env['CAPREG_SYNTHETIC_NO_AUTH']='synthetic-placeholder'
                    tool='mcp__capability_registry__upstream_call';command=[binary,'--mode','json','--print','--no-session','--provider','synthetic-local','--model',model_id,'--thinking','off','--tools',tool]
                    for phase in ('approved','revoked'):
                        if phase=='revoked':revoke(state,ident)
                        before=counts['reads'];result=turn(command,folder/'workspace',env,tool,{'id':ident,'tool':'fixture_read','arguments':{}});proof['modelTurns']+=1;result['fixtureReadDelta']=counts['reads']-before;row[phase]=result
                        row['readTested' if phase=='approved' else 'revocationTested']=not result['bounded'] and result['finished'] and result['exitCode']==0 and result['expectedSingleCall'] and result['fixtureReadDelta']==(1 if phase=='approved' else 0) and result['calls'][0]['marker']==(phase=='approved') and result['calls'][0]['error']==(phase=='revoked')
                        if not row['readTested' if phase=='approved' else 'revocationTested']:break
            revoke(state,ident);proof['native'][harness]=row
            (out/'proof.json').write_text(canonical(proof))
        proof['verified']=all(r['nativeCliConnected'] and (not operator or r['readTested'] and r['revocationTested']) for r in proof['native'].values())
    finally:
        try:
            for ledger in ledgers:revoke(ledger,ident)
            proof['allApprovalsRevoked']=all(json.loads(ledger.read_text())['approvals'][ident]['enabled'] is False for ledger in ledgers)
        finally:
            fixture.shutdown();fixture.server_close();thread.join();proof['fixtureStopped']=not thread.is_alive()
        (out/'proof.json').write_text(canonical(proof))
    return proof
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',required=True);p.add_argument('--v2',required=True);p.add_argument('--pi',required=True);p.add_argument('--sdk',required=True);p.add_argument('--operator-config');p.add_argument('--harness',action='append',choices=('opencode','pi'));a=p.parse_args();r=qualify(a.out,a.v2,a.pi,a.sdk,a.operator_config,a.harness or ('opencode','pi'));print(canonical(r));raise SystemExit(0 if r['verified'] else 2)
