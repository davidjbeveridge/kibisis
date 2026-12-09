"""No-model native installer checks. Every command uses a new disposable home."""
import json,os,pathlib,shutil,subprocess,sys,tempfile,unittest
from capreg.core import canonical
from capreg import interop,watch
from capreg.operations import digest
from capreg.managed import initialize
from test_catalog_workflow import document
ROOT=pathlib.Path(__file__).resolve().parents[1]
SDK=pathlib.Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
V1=ROOT/'local/opencode-runtime/node_modules/opencode-ai/bin/opencode.exe'
PI=pathlib.Path(os.environ.get('CAPREG_TEST_PI_BINARY','/nonexistent/capreg-pi'))
V2=pathlib.Path.home()/'.local/share/capability-registry/opencode-v2-2026-11-22/runtime/opencode'
class NativeInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name).resolve()
        for name in ['home','config','data','cache','state','codex','claude','pi','work']:(self.root/name).mkdir()
        self.env={'PATH':'/opt/homebrew/bin:/usr/bin:/bin','HOME':str(self.root/'home'),'XDG_CONFIG_HOME':str(self.root/'config'),
                  'XDG_DATA_HOME':str(self.root/'data'),'XDG_CACHE_HOME':str(self.root/'cache'),'XDG_STATE_HOME':str(self.root/'state'),
                  'CODEX_HOME':str(self.root/'codex'),'CLAUDE_CONFIG_DIR':str(self.root/'claude'),'PI_CODING_AGENT_DIR':str(self.root/'pi'),
                  'OPENCODE_CONFIG_DIR':str(self.root/'config'),'OPENCODE_DISABLE_AUTOUPDATE':'true','OPENCODE_DISABLE_DEFAULT_PLUGINS':'true','PYTHONDONTWRITEBYTECODE':'1'}
        self.doc=document();self.registry=self.root/'registry.json';self.registry.write_text(canonical(self.doc));self.ledger=self.root/'ledger.json';initialize(self.ledger)
    def cli(self,binary,*args):
        r=subprocess.run([str(binary),*args,*(['--standalone'] if pathlib.Path(binary)==V2 and args[:2]==('mcp','list') else [])],cwd=self.root/'work',env=self.env,capture_output=True,text=True,timeout=25)
        self.assertEqual(r.returncode,0,'isolated native MCP command failed; raw output suppressed')
        return r.stdout
    def capture(self,file,k):
        state=self.root/'watch.json';queue=self.root/'queue'
        watch.init(state,[{'path':str(file),'harness':k}],queue)
        return state,queue
    def tick(self,state,now):
        watch.tick(state,[self.registry],now=now)
        return watch.tick(state,[self.registry],now=now+2)
    def add_facade(self,file,k,harness):
        self.doc['profiles']['test']['harness']=harness;self.registry.write_text(canonical(self.doc))
        out=self.root/'plan.json';receipt=self.root/'receipt.json'
        interop.plan(file,k,[self.registry],'test',SDK,self.ledger,out)
        interop.apply(out,digest(out),receipt)
        return receipt
    @unittest.skipUnless(shutil.which('codex') and SDK.is_dir(),'native Codex/SDK not installed')
    def test_codex_real_add_remove_observed_and_registry_export_read_by_native_cli(self):
        binary=shutil.which('codex');file=self.root/'codex/config.toml';file.write_text('model="synthetic-operator-owned"\n')
        state,queue=self.capture(file,'codex')
        self.cli(binary,'mcp','add','fixture_import','--','/usr/bin/true')
        self.assertEqual(self.tick(state,0)['proposals'][0]['nativeChange'],'added')
        self.cli(binary,'mcp','remove','fixture_import')
        self.assertEqual(self.tick(state,4)['proposals'][0]['nativeChange'],'removed')
        receipt=self.add_facade(file,'codex','codex')
        self.assertIn('capability_registry',self.cli(binary,'mcp','list','--json'))
        interop.rollback(receipt,digest(receipt))
        self.assertIn('synthetic-operator-owned',file.read_text())
    @unittest.skipUnless(shutil.which('claude') and SDK.is_dir(),'native Claude/SDK not installed')
    def test_claude_real_add_json_remove_observed_and_export_native_read(self):
        binary=shutil.which('claude');file=self.root/'work/.mcp.json';file.write_text('{"mcpServers":{}}')
        state,queue=self.capture(file,'claude')
        self.cli(binary,'mcp','add-json','--scope','project','fixture_import','{"command":"/usr/bin/true","args":[]}')
        self.assertEqual(self.tick(state,0)['proposals'][0]['nativeChange'],'added')
        self.cli(binary,'mcp','remove','--scope','project','fixture_import')
        self.assertEqual(self.tick(state,4)['proposals'][0]['nativeChange'],'removed')
        receipt=self.add_facade(file,'claude','claude')
        self.assertIn('capability_registry',self.cli(binary,'mcp','get','capability_registry'))
        interop.rollback(receipt,digest(receipt))
    @unittest.skipUnless(V2.is_file() and SDK.is_dir(),'pinned native V2/SDK not installed')
    def test_opencode_v2_native_add_watch_and_bounded_connection(self):
        file=self.root/'work/opencode.json';file.write_text('{"mcp":{"servers":{}},"update":"disable"}')
        self.env['OPENCODE_CONFIG']=str(file)
        state,queue=self.capture(file,'opencode-v2')
        self.cli(V2,'mcp','add','fixture_import','--','/usr/bin/true')
        self.assertEqual(self.tick(state,0)['proposals'][0]['nativeChange'],'added')
        # Installed 2.3.2 has native add but no native remove; use documented config editing.
        file.write_text('{"$schema":"https://opencode.ai/config.json","mcp":{"servers":{}},"update":"disable"}')
        self.assertEqual(self.tick(state,4)['proposals'][0]['nativeChange'],'removed')
        receipt=self.add_facade(file,'opencode-v2','opencode')
        self.assertIn('capability_registry',interop.parse(file.read_bytes(),'opencode-v2'))
        from examples.native_management_probe import server,wait_connected
        with server(V2,self.root/'work',self.env) as (request,url,env):
            self.assertTrue(wait_connected(request,'capability_registry')['connected'])
            result=subprocess.run([str(V2),'--server',url,'mcp','list'],cwd=self.root/'work',env=env,capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0)
            self.assertIn('capability_registry',result.stdout)
            self.assertIn('connected',result.stdout.lower())
        interop.rollback(receipt,digest(receipt))
    @unittest.skipUnless(PI.is_file() and SDK.is_dir(),'explicit isolated Pi runtime/SDK unavailable')
    def test_pi_native_installer_watch_export_connection_and_rollback(self):
        self.assertEqual(self.cli(PI,'--version').strip(),'1.6.0')
        file=self.root/'pi/mcp.json';file.write_text('{"mcpServers":{}}')
        state,queue=self.capture(file,'pi')
        self.cli(PI,'mcp','add','fixture_import','--','/usr/bin/true')
        self.assertEqual(self.tick(state,0)['proposals'][0]['nativeChange'],'added')
        self.cli(PI,'mcp','remove','fixture_import')
        self.assertEqual(self.tick(state,4)['proposals'][0]['nativeChange'],'removed')
        receipt=self.add_facade(file,'pi','pi')
        self.assertEqual(json.loads(file.read_text())['mcpServers']['capability_registry']['exposure'],'direct')
        result=json.loads(self.cli(PI,'mcp','list','--json'))
        row=next(r for r in result['servers'] if r['name']=='capability_registry')
        self.assertEqual(row['state'],'connected');self.assertIn('catalog_search',row['tools']);self.assertIn('upstream_call',row['tools'])
        interop.rollback(receipt,digest(receipt));self.assertNotIn('capability_registry',file.read_text())
    @unittest.skipUnless(V1.is_file() and SDK.is_dir(),'pinned native V1/SDK not installed')
    def test_opencode_v1_config_and_paperclip_legacy_inheritance_without_model(self):
        for k,harness in [('opencode-v1','opencode'),('paperclip-v1','paperclip')]:
            file=self.root/'work/opencode.json';file.write_text('{"$schema":"https://opencode.ai/config.json","mcp":{},"autoupdate":false}')
            self.env['OPENCODE_CONFIG']=str(file)
            # Use separate review outputs for each independent adapter lane.
            for name in ['plan.json','receipt.json']:
                p=self.root/name
                if p.exists():p.unlink()
            receipt=self.add_facade(file,k,harness)
            status=self.cli(V1,'mcp','list')
            self.assertIn('capability_registry',status)
            self.assertIn('connected',status.lower())
            self.assertNotIn('failed',status.lower())
            interop.rollback(receipt,digest(receipt))
if __name__=='__main__':unittest.main()
