import json,os,pathlib,subprocess,sys,tempfile,unittest
from unittest.mock import patch
from capreg.core import canonical,RegistryError
from capreg.managed import initialize
from capreg.codexinstall import server_entry,preview,apply_plan,digest
ROOT=pathlib.Path(__file__).resolve().parents[1]
class NativeSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name).resolve()
        self.native=self.root/'config.toml';self.native.write_text('model="SYNTHETIC_NATIVE_MODEL"\n[other]\ncredential="SYNTHETIC_PRIVATE_VALUE"\n')
        self.registry=self.root/'global.json';self.registry.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{},'profiles':{'test':{'harness':'codex','approvedInstalled':True,'catalogAccess':True,'expose':[]}}}))
        self.state=self.root/'state.json';initialize(self.state)
        self.cmd=['/usr/bin/true',str(ROOT/'capreg/mcp_server.mjs'),'/sdk','/usr/bin/true','test',str(self.registry)]
    def test_managed_entry_needs_explicit_ledger_and_never_embeds_native_inference(self):
        with patch('capreg.codexinstall.mcp_command',return_value=self.cmd):
            entry=server_entry([self.registry],'test','/sdk','/usr/bin/true','/usr/bin/true',self.state)
        self.assertIn('upstream_call',entry['enabled_tools']);self.assertIn('catalog_search',entry['enabled_tools'])
        self.assertEqual(entry['env']['CAPREG_MACHINE_STATE'],str(self.state));self.assertEqual(entry['env']['CAPREG_READ_ONLY_CEILING'],'1')
        self.assertNotIn('model',json.dumps(entry))
        d=json.loads(self.registry.read_text());d['profiles']['test']['approvedInstalled']=False;self.registry.write_text(canonical(d))
        with self.assertRaises(RegistryError):server_entry([self.registry],'test','/sdk','/usr/bin/true','/usr/bin/true',self.state)
    def test_native_plan_has_no_unrelated_values_and_refuses_stale_inputs_or_tamper(self):
        plan=self.root/'plan.json'
        with patch('capreg.codexinstall.mcp_command',return_value=self.cmd):
            preview(self.native,[self.registry],'test','/sdk','/usr/bin/true','/usr/bin/true',self.state,plan)
        self.assertNotIn('SYNTHETIC_PRIVATE_VALUE',plan.read_text());self.assertNotIn('SYNTHETIC_NATIVE_MODEL',plan.read_text())
        with self.assertRaises(RegistryError):apply_plan(plan,'0'*64,'/unused','/unused')
        self.state.write_text(self.state.read_text()+'\n')
        with self.assertRaises(RegistryError):apply_plan(plan,digest(plan.read_bytes()),'/unused','/unused')
    def test_canonical_entrypoint_symlink_runs_without_pythonpath_or_launcher(self):
        alias=self.root/'capreg';alias.symlink_to(ROOT/'bin/capreg')
        r=subprocess.run([str(alias),'--version'],cwd=self.root,env={'PATH':os.environ['PATH']},capture_output=True,text=True,check=True)
        self.assertEqual(r.stdout.strip(),__import__('capreg').__version__)
