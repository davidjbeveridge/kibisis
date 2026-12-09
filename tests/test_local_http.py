"""Real bounded HTTP transport, exact review gates, revocation and negative cases."""
from copy import deepcopy
import importlib.util,json,os,pathlib,subprocess,sys,tempfile,threading,unittest
from unittest.mock import patch
from capreg.core import RegistryError,canonical,resolve,load,plan
from capreg.local_http import endpoint,contract_hash,activate,bind,Session
from capreg.managed import initialize,fingerprint,approve,revoke
from capreg.runtime import call_tool
from capreg.operations import digest
from capreg.installation import plan as install_plan,install_fixture
from test_catalog_workflow import document
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('local_fixture',ROOT/'capreg/fixture_http.py')
FIX=importlib.util.module_from_spec(spec);spec.loader.exec_module(FIX)
def expected():
    return {'protocolVersion':'2025-06-18','serverVersion':'1.0.0','tools':[{k:t[k] for k in ('name','inputSchema','annotations')} for t in FIX.TOOLS]}
class LocalHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name).resolve()
        self.state=self.root/'machine.json';initialize(self.state)
        self.server=FIX.create_server();self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.addCleanup(self.close)
        self.url='http://127.0.0.1:'+str(self.server.server_port)+'/mcp'
        self.doc=document();self.doc['capabilities']['mcp.synthetic'].update(url=self.url,readOnly=True)
        self.artifact=self.root/'reviewed-server.py';self.artifact.write_bytes((ROOT/'capreg/fixture_http.py').read_bytes())
        self.env=patch.dict(os.environ,{'CAPREG_MACHINE_STATE':str(self.state),'CAPREG_SDK_ROOT':'fixture-not-needed'})
        self.env.start();self.addCleanup(self.env.stop)
    def close(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=2)
    def activation(self,**kw):
        d=self.doc;e=d['capabilities']['mcp.synthetic']
        args=dict(doc=d,state=self.state,ident='mcp.synthetic',url=self.url,expected_contract=expected(),expected_contract_sha=contract_hash(expected()),owner='David fixture',clients=['opencode'],expected_entry=fingerprint(e),artifacts=[self.artifact])
        args.update(kw);return activate(**args)
    def read(self):
        return call_tool(self.doc,'test','upstream_call',{'id':'mcp.synthetic','tool':'fixture_read','arguments':{}})
    def test_port_and_self_report_do_not_grant_approval(self):
        self.assertTrue(Session(self.url,expected()).verify()['verified'])
        self.assertFalse(call_tool(self.doc,'test','catalog_describe',{'id':'mcp.synthetic'})['entries'][0]['callable'])
        with self.assertRaises(RegistryError):self.read()
        with self.assertRaises(RegistryError):approve(self.doc,self.state,'mcp.synthetic',['opencode'],'David',fingerprint(self.doc['capabilities']['mcp.synthetic']),[self.artifact])
    def test_activation_real_read_then_deactivate(self):
        self.activation()
        row=call_tool(self.doc,'test','catalog_describe',{'id':'mcp.synthetic'})['entries'][0]
        self.assertTrue(row['callable']);self.assertEqual(row['localReadiness'],'ready')
        self.assertIn('CAPREG_LOCAL_FIXTURE_OK',canonical(self.read()))
        revoke(self.state,'mcp.synthetic')
        with self.assertRaises(RegistryError):self.read()
    def test_unavailable_service_and_changed_artifacts_fail_closed(self):
        self.activation();self.artifact.write_text('changed')
        with self.assertRaises(RegistryError):self.read()
        self.artifact.write_bytes((ROOT/'capreg/fixture_http.py').read_bytes())
        self.server.shutdown()
        with self.assertRaises(RegistryError):self.read()
        self.assertFalse(call_tool(self.doc,'test','catalog_describe',{'id':'mcp.synthetic'})['entries'][0]['callable'])
    def test_endpoint_metadata_identity_and_tool_schema_drift_block(self):
        self.activation()
        e=self.doc['capabilities']['mcp.synthetic'];old=e['url'];e['url']='http://127.0.0.1:1/mcp'
        with self.assertRaises(RegistryError):self.read()
        e['url']=old;original=deepcopy(FIX.TOOLS)
        try:
            FIX.TOOLS[0]['inputSchema']['properties']={'new':{'type':'string'}}
            with self.assertRaises(RegistryError):self.read()
        finally:FIX.TOOLS[:]=original
    def test_exact_contract_hash_artifacts_and_clients_required(self):
        before=self.state.read_bytes()
        for values in [{'expected_contract_sha':'0'*64},{'artifacts':[]},{'expected_entry':'0'*64},{'clients':['unsupported']},{'owner':''}]:
            with self.subTest(values=list(values)),self.assertRaises(RegistryError):self.activation(**values)
            self.assertEqual(self.state.read_bytes(),before)
    def test_http_hosted_and_nonliteral_or_credential_urls_rejected(self):
        for url in ['http://localhost:123/mcp','http://127.0.0.1.evil.example:123/mcp','http://127.0.0.1:123/mcp?token=x','http://user@127.0.0.1:123/mcp','http://192.168.1.2:123/mcp','https://127.0.0.1:123/mcp','http://127.0.0.1:123/other','http://2130706433:123/mcp']:
            with self.subTest(url=url),self.assertRaises(RegistryError):endpoint(url)
        self.doc['profiles']['test'].update(approvedInstalled=False,expose=['mcp.synthetic'])
        self.doc['capabilities']['mcp.synthetic'].pop('runtimeScope')
        with self.assertRaises(RegistryError):self.read()
        exported=plan(self.doc,'opencode','test')
        self.assertEqual(exported['mcpServers'],{})
    def test_proxies_and_redirects_cannot_escape_loopback(self):
        with patch.dict(os.environ,{'HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1','ALL_PROXY':'http://127.0.0.1:1','NO_PROXY':''}):
            self.assertTrue(Session(self.url,expected()).verify()['verified'])
        class Redirect(FIX.Handler):
            def do_POST(self):self.reply(302,headers={'Location':'http://192.0.2.1:99/mcp'})
        server=FIX.create_server(handler=Redirect);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with self.assertRaises(RegistryError):Session('http://127.0.0.1:'+str(server.server_port)+'/mcp',expected()).verify()
        finally:server.shutdown();server.server_close();thread.join()
    def test_sse_post_response_supported_without_legacy_sse_transport(self):
        class SSE(FIX.Handler):
            def reply(self,code,value=None,headers=None):
                if value is None:return super().reply(code,value,headers)
                raw=('id: primer\ndata: \n\nid: reply\nevent: message\ndata: '+json.dumps(value)+'\n\n').encode()
                self.send_response(code);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        server=FIX.create_server(handler=SSE);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:self.assertTrue(Session('http://127.0.0.1:'+str(server.server_port)+'/mcp',expected()).verify()['verified'])
        finally:server.shutdown();server.server_close();thread.join()
    def test_install_plan_copies_only_pinned_fixture_and_binding_never_approves(self):
        g=self.root/'global.json';d=document();g.write_text(canonical(d))
        p=self.root/'install.json';install_plan(d,'mcp.synthetic',p)
        result=install_fixture(p,digest(p),self.root/'installed')
        self.assertFalse(result['activated']);self.assertEqual(pathlib.Path(result['artifact']).read_bytes(),(ROOT/'capreg/fixture_http.py').read_bytes())
        overlay=self.root/'machine-binding.json'
        bind(d,'mcp.synthetic',self.url,fingerprint(d['capabilities']['mcp.synthetic']),overlay)
        resolved=resolve([load(g),load(overlay)])
        self.assertEqual(resolved['capabilities']['mcp.synthetic']['url'],self.url)
        self.assertEqual(json.loads(self.state.read_text())['approvals'],{})
        p.write_text(p.read_text().replace(result['recipe'],'unknown-recipe'))
        with self.assertRaises(RegistryError):install_fixture(p,digest(p),self.root/'unapproved')
    def test_mixed_catalog_verifies_all_but_exposes_only_explicit_read_subset(self):
        original=deepcopy(FIX.TOOLS)
        try:
            FIX.TOOLS.append({'name':'fixture_edit','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':False,'destructiveHint':True}})
            contract=expected();self.activation(expected_contract=contract,expected_contract_sha=contract_hash(contract))
            tools=call_tool(self.doc,'test','upstream_tools',{'id':'mcp.synthetic'})['tools']
            self.assertEqual([t['name'] for t in tools],['fixture_read'])
            self.assertIn('CAPREG_LOCAL_FIXTURE_OK',canonical(self.read()))
            with self.assertRaises(RegistryError):call_tool(self.doc,'test','upstream_call',{'id':'mcp.synthetic','tool':'fixture_edit','arguments':{}})
            FIX.TOOLS[1]['inputSchema']['properties']={'drift':{'type':'string'}}
            with self.assertRaises(RegistryError):self.read()
        finally:FIX.TOOLS[:]=original
    def test_missing_hints_require_independent_review_and_explicit_mutation_is_denied(self):
        original=deepcopy(FIX.TOOLS)
        try:
            FIX.TOOLS[0]['annotations']={};contract=expected()
            with self.assertRaises(RegistryError):self.activation(expected_contract=contract,expected_contract_sha=contract_hash(contract))
            self.activation(expected_contract=contract,expected_contract_sha=contract_hash(contract),read_only_reviewed=True)
            self.assertIn('CAPREG_LOCAL_FIXTURE_OK',canonical(self.read()))
            FIX.TOOLS[0]['annotations']={'readOnlyHint':False};contract=expected()
            with self.assertRaises(RegistryError):self.activation(expected_contract=contract,expected_contract_sha=contract_hash(contract),read_only_reviewed=True)
        finally:FIX.TOOLS[:]=original
    def test_builtin_inspect_select_cli_stages_contract_and_never_activates(self):
        global_file=self.root/'shared.json';d=document();global_file.write_text(canonical(d));binding=self.root/'binding.json'
        bind(d,'mcp.synthetic',self.url,fingerprint(d['capabilities']['mcp.synthetic']),binding)
        contract_file=self.root/'inspected.json';args=[sys.executable,'-m','capreg','--config',str(global_file),'--config',str(binding)]
        r=subprocess.run([*args,'local-inspect','--id','mcp.synthetic','--out',str(contract_file)],cwd=ROOT,capture_output=True,text=True,check=True)
        reviewed=json.loads(r.stdout);self.assertEqual(contract_file.stat().st_mode&0o777,0o600);self.assertFalse(reviewed['activated']);self.assertEqual(reviewed['toolsCalled'],0)
        r=subprocess.run([*args,'local-select','--target',str(binding),'--id','mcp.synthetic','--contract',str(contract_file),'--expected-contract-sha256',reviewed['contractSha256'],'--expected-sha256',digest(binding),'--tool','fixture_read'],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertFalse(json.loads(r.stdout)['activated']);self.assertEqual(load(binding)['capabilities']['mcp.synthetic']['tools'],['fixture_read'])
        self.assertEqual(json.loads(self.state.read_text())['approvals'],{})

    def test_standalone_install_fixture_cli_without_registry_layers(self):
        p=self.root/'cli-install.json';install_plan(self.doc,'mcp.synthetic',p)
        r=subprocess.run([sys.executable,'-m','capreg','install-fixture','--plan',str(p),'--expected-sha256',digest(p),'--out',str(self.root/'cli-installed')],cwd=ROOT,capture_output=True,text=True,check=True)
        result=json.loads(r.stdout);self.assertTrue(result['installed']);self.assertFalse(result['activated'])
        self.assertEqual(json.loads(self.state.read_text())['approvals'],{})
    def test_local_cli_activate_and_read_do_not_need_sdk_or_model(self):
        d=self.root/'global.json';d.write_text(canonical(self.doc));c=self.root/'contract.json';c.write_text(canonical(expected()))
        args=[sys.executable,'-m','capreg','--config',str(d)]
        subprocess.run([*args,'local-activate','--state',str(self.state),'--id','mcp.synthetic','--url',self.url,'--contract',str(c),'--expected-contract-sha256',contract_hash(expected()),'--owner','CLI fixture','--client','opencode','--expected-sha256',fingerprint(self.doc['capabilities']['mcp.synthetic']),'--artifact',str(self.artifact)],cwd=ROOT,capture_output=True,text=True,check=True)
        r=subprocess.run([*args,'tool','--profile','test','--name','upstream_call','--arguments','{"id":"mcp.synthetic","tool":"fixture_read","arguments":{}}'],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertIn('CAPREG_LOCAL_FIXTURE_OK',r.stdout)
    @unittest.skipUnless((pathlib.Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk').is_dir(),'installed SDK unavailable; no automatic install')
    def test_real_sdk_management_tools_all_supported_profiles_no_model(self):
        import shutil
        sdk=pathlib.Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
        for harness in ('paperclip','opencode','codex','claude','pi'):
            with self.subTest(harness=harness):
                state=self.root/(harness+'.machine.json');initialize(state)
                d=deepcopy(self.doc);d['profiles']['test']['harness']=harness
                file=self.root/(harness+'.global.json');file.write_text(canonical(d))
                c=self.root/'contract.json';c.write_text(canonical(expected()))
                request=self.root/(harness+'.request.json');out=self.root/(harness+'.proof.json')
                request.write_text(canonical({'configs':[str(file)],'profile':'test','state':str(state),'queue':str(self.root/(harness+'.queue')),
                    'id':'mcp.synthetic','harness':harness,'url':self.url,'contract':str(c),'contractSha256':contract_hash(expected()),
                    'entrySha256':fingerprint(d['capabilities']['mcp.synthetic']),'artifact':str(self.artifact)}))
                result=subprocess.run([shutil.which('node'),str(ROOT/'examples/verify_registry_management.mjs'),str(sdk),sys.executable,str(ROOT),str(request),str(out)],cwd=ROOT,capture_output=True,text=True,timeout=60)
                self.assertEqual(result.returncode,0,'real SDK fixture verification failed; diagnostics suppressed')
                proof=json.loads(out.read_text());self.assertTrue(proof['verified']);self.assertEqual(proof['modelPrompts'],0)

if __name__=='__main__':unittest.main()
