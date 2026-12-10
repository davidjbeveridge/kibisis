"""Each declared native MCP surface: additive export, reverse detection, review only."""
import json,os,pathlib,tempfile,unittest
from unittest.mock import patch
from capreg.core import RegistryError,canonical,load
from capreg.operations import digest
from capreg import interop,watch,proposals
from tests.test_catalog_workflow import document

class NativeInteropTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name).resolve()
        self.registry=self.root/'global.json';self.doc=document();self.registry.write_text(canonical(self.doc))
        self.sdk=self.root/'sdk';self.ledger=self.root/'ledger.json'
    def config(self,kind,servers=None):
        servers={} if servers is None else servers
        file=self.root/(kind+('.toml' if kind=='codex' else '.yaml' if kind=='hermes' else '.json'))
        if kind=='codex':
            from capreg.codexinstall import toml_value
            raw='model = "OPERATOR_MODEL"\n# Keep operator comments\n[model_providers.owned]\nbase_url = "https://operator.invalid/v1"\nenv_key = "OPERATOR_REF"\n'
            for name,e in servers.items():raw+='\n[mcp_servers.'+name+']\n'+''.join(k+' = '+toml_value(v)+'\n' for k,v in e.items())
            file.write_text(raw)
        elif kind=='hermes':
            rows=['model: "OPERATOR_MODEL"','provider:','  owned:','    apiKey: "INLINE_SYNTHETIC_SENTINEL"',
                  '    baseURL: "https://operator.invalid/v1"','mcp_servers:']
            for name,e in servers.items():
                rows.append('  '+name+':')
                for key,value in e.items():
                    if isinstance(value,list):
                        if not value:rows.append('    '+key+': []')
                        else:
                            rows.append('    '+key+':')
                            rows.extend('    - '+json.dumps(item) for item in value)
                    elif isinstance(value,dict):
                        if not value:rows.append('    '+key+': {}')
                        else:
                            rows.append('    '+key+':')
                            rows.extend('      '+json.dumps(k)+': '+json.dumps(v) for k,v in value.items())
                    else:rows.append('    '+key+': '+json.dumps(value))
            file.write_text('\n'.join(rows)+'\n')
        else:
            d={'model':'OPERATOR_MODEL','provider':{'owned':{'apiKey':'INLINE_SYNTHETIC_SENTINEL','baseURL':'https://operator.invalid/v1'}}}
            cursor=d
            keys=interop.path_keys(kind)
            for key in keys[:-1]:cursor=cursor.setdefault(key,{})
            cursor[keys[-1]]=servers;file.write_text(json.dumps(d,indent=2)+'\n')
        return file
    def export(self,k,file,out,watch_state=None):
        self.doc['profiles']['test']['harness']='opencode' if k.startswith('opencode-') else 'paperclip' if k=='paperclip-v1' else k
        self.registry.write_text(canonical(self.doc))
        with patch('capreg.interop.mcp_command' if False else 'capreg.runtime.mcp_command',return_value=['/node',str(pathlib.Path(interop.__file__).with_name('mcp_server.mjs')),'/sdk','/python','test',str(self.registry)]):
            interop.plan(file,k,[self.registry],'test',self.sdk,None,out)
            receipt=out.with_suffix('.receipt.json')
            result=interop.apply(out,digest(out),receipt,watch_state)
        return receipt,result
    def test_all_harness_surfaces_export_preserve_inference_then_rollback(self):
        for k in interop.KINDS:
            with self.subTest(k=k):
                file=self.config(k);original=file.read_bytes();out=self.root/(k+'.plan')
                receipt,result=self.export(k,file,out)
                self.assertIn(interop.NAME,interop.parse(file.read_bytes(),k))
                # No full private native config copied into the plan or recovery.
                self.assertNotIn('INLINE_SYNTHETIC_SENTINEL',out.read_text()+receipt.read_text())
                self.assertNotIn('OPERATOR_MODEL',out.read_text()+receipt.read_text())
                self.assertIn(b'OPERATOR_MODEL',file.read_bytes())
                self.assertFalse(result['activationGranted'])
                interop.rollback(receipt,digest(receipt));self.assertEqual(file.read_bytes(),original)
    def test_jsonc_atomic_add_preserves_comments_trailing_commas_and_rollback(self):
        file=self.root/'native.jsonc';raw=b'{//root\n"model":"owned", "mcp":{"servers":{/* keep */"prior":{"type":"remote","url":"https://example.invalid/mcp"},}},}\n'
        file.write_bytes(raw);out=self.root/'jsonc.plan';receipt,_=self.export('opencode-v2',file,out)
        self.assertIn(b'/* keep */',file.read_bytes());self.assertEqual(set(interop.parse(file.read_bytes(),'opencode-v2')),{'prior',interop.NAME})
        interop.rollback(receipt,digest(receipt));self.assertEqual(file.read_bytes(),raw)
    def test_native_edits_and_plan_tamper_conflict_without_overwrite(self):
        self.doc['profiles']['test']['harness']='claude';self.registry.write_text(canonical(self.doc))
        file=self.config('claude');out=self.root/'change.plan'
        with patch('capreg.runtime.mcp_command',return_value=['/node',str(pathlib.Path(interop.__file__).with_name('mcp_server.mjs')),'sdk']):
            interop.plan(file,'claude',[self.registry],'test',self.sdk,None,out)
            file.write_text('{"mcpServers":{},"changed":true}')
            with self.assertRaises(RegistryError):interop.apply(out,digest(out),self.root/'r.json')
        self.assertIn('changed',file.read_text())
    def test_existing_foreign_namespace_and_duplicate_keys_fail_closed(self):
        file=self.config('claude',{interop.NAME:{'command':'/usr/bin/true'}})
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']):
            with self.assertRaises(RegistryError):interop.plan(file,'claude',[self.registry],'test',self.sdk,None,self.root/'bad.plan')
        with self.assertRaises(RegistryError):interop.parse(b'{"mcpServers":{"same":{},"same":{}}}','claude')
    def test_watcher_every_harness_stages_add_edit_remove_and_batches(self):
        for k in interop.KINDS:
            with self.subTest(k=k):
                file=self.config(k);state=self.root/(k+'.watch');queue=self.root/(k+'.queue')
                watch.init(state,[{'path':str(file),'harness':k}],queue)
                local={'command':'/usr/bin/true','args':[]};remote={'url':'https://example.invalid/mcp','headers':{'Authorization':'INLINE_SYNTHETIC_SECRET'}}
                self.config(k,{'local':local,'remote':remote})
                self.assertFalse(watch.tick(state,[self.registry],now=0)['proposals'])
                added=watch.tick(state,[self.registry],now=2)['proposals'];self.assertEqual(len(added),2)
                self.assertTrue(all(r['nativeChange']=='added' for r in added))
                # Atomic native save, then a second edit before stabilization.
                self.config(k,{'local':{'command':'/usr/bin/false'},'remote':remote})
                self.assertFalse(watch.tick(state,[self.registry],now=3)['proposals'])
                self.config(k,{'local':{'command':'/bin/echo'}})
                self.assertFalse(watch.tick(state,[self.registry],now=4)['proposals'])
                changes=watch.tick(state,[self.registry],now=6)['proposals']
                self.assertEqual(sorted(r['nativeChange'] for r in changes),['edited','removed'])
                self.assertFalse(watch.tick(state,[self.registry],now=8)['proposals'])
                for p in queue.glob('*.json'):
                    text=p.read_text()
                    for secret in ('INLINE_SYNTHETIC_SECRET','/usr/bin','/bin/echo','Authorization','https://example.invalid'):
                        self.assertNotIn(secret,text)
                removal=next(r for r in changes if r['nativeChange']=='removed')
                with self.assertRaises(RegistryError):
                    proposals.review([self.registry],self.registry,queue,removal['proposalId'],removal['proposalSha256'],'David',self.root/(k+'.remove-plan'))
    def test_malformed_missing_incomplete_config_never_invents_removals(self):
        file=self.config('claude',{'one':{'command':'/usr/bin/true'}});state=self.root/'watch';queue=self.root/'queue'
        watch.init(state,[{'path':str(file),'harness':'claude'}],queue)
        for raw in ['{','{"mcpServers":{"one":{}}}','{"mcpServers":[]}']:
            file.write_text(raw);r=watch.tick(state,[self.registry],now=4)
            self.assertEqual(r['unavailable'],1);self.assertFalse(r['proposals'])
        file.unlink();r=watch.tick(state,[self.registry],now=8);self.assertEqual(r['unavailable'],1);self.assertFalse(r['proposals'])
        self.config('claude',{});watch.tick(state,[self.registry],now=10)
        self.assertEqual(watch.tick(state,[self.registry],now=12)['proposals'][0]['nativeChange'],'removed')
    def test_registry_origin_write_and_rollback_suppressed_external_edit_captured(self):
        file=self.config('claude');state=self.root/'watch';queue=self.root/'queue'
        watch.init(state,[{'path':str(file),'harness':'claude'}],queue)
        receipt,_=self.export('claude',file,self.root/'export.plan',state)
        r=watch.tick(state,[self.registry],now=2);self.assertEqual(r['feedbackSuppressed'],1);self.assertFalse(r['proposals'])
        interop.rollback(receipt,digest(receipt),state)
        self.assertEqual(watch.tick(state,[self.registry],now=3)['feedbackSuppressed'],1)
        self.config('claude',{'new':{'url':'https://example.invalid/mcp'}})
        watch.tick(state,[self.registry],now=4)
        self.assertEqual(len(watch.tick(state,[self.registry],now=6)['proposals']),1)
    def test_atomic_replace_and_capture_existing_are_explicit(self):
        file=self.config('opencode-v1',{'one':{'type':'local','command':['/usr/bin/true']}})
        state=self.root/'watch';queue=self.root/'queue'
        watch.init(state,[{'path':str(file),'harness':'opencode-v1'}],queue,capture_existing=True)
        watch.tick(state,[self.registry],now=0)
        self.assertEqual(len(watch.tick(state,[self.registry],now=2)['proposals']),1)
        temp=file.with_suffix('.new');temp.write_text('{"mcp":{}}');os.replace(temp,file)
        watch.tick(state,[self.registry],now=3)
        self.assertEqual(watch.tick(state,[self.registry],now=5)['proposals'][0]['nativeChange'],'removed')
    def test_cross_harness_profile_export_cannot_borrow_another_approval_scope(self):
        file=self.config('claude')
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']):
            with self.assertRaisesRegex(RegistryError,'harness'):
                interop.plan(file,'claude',[self.registry],'test',self.sdk,None,self.root/'wrong.plan')

    def test_cli_plan_apply_poll_and_rollback(self):
        import subprocess,sys,shutil
        if not shutil.which('node'):self.skipTest('installed Node required')
        sdk=self.root/'sdk'
        for name in ('server/mcp.js','server/stdio.js','client/index.js','client/stdio.js'):
            p=sdk/'dist/esm'/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('// fixture')
        from capreg.managed import initialize
        initialize(self.ledger)
        self.doc['profiles']['test']['harness']='claude';self.registry.write_text(canonical(self.doc))
        file=self.config('claude');targets=self.root/'targets.json';targets.write_text(json.dumps([{'path':str(file),'harness':'claude'}]))
        state=self.root/'watch';queue=self.root/'queue';plan=self.root/'cli-plan';receipt=self.root/'cli-receipt'
        base=[sys.executable,'-m','capreg','--config',str(self.registry)]
        def cli(*args):
            result=subprocess.run([*base,*args],cwd=pathlib.Path(__file__).resolve().parents[1],capture_output=True,text=True,check=True)
            return json.loads(result.stdout)
        cli('watch-init','--state',str(state),'--targets',str(targets),'--queue',str(queue))
        cli('harness-plan','--native-config',str(file),'--harness','claude','--profile','test','--sdk-root',str(sdk),'--state',str(self.ledger),'--out',str(plan))
        cli('harness-apply','--plan',str(plan),'--expected-sha256',digest(plan),'--receipt',str(receipt),'--watch-state',str(state))
        result=cli('watch-poll','--state',str(state))
        self.assertEqual(result['iterations'][0]['feedbackSuppressed'],1)
        cli('harness-rollback','--receipt',str(receipt),'--expected-sha256',digest(receipt),'--watch-state',str(state))
        self.assertNotIn(interop.NAME,interop.parse(file.read_bytes(),'claude'))

    def test_tampered_native_plan_cannot_inject_extra_environment_or_command(self):
        self.doc['profiles']['test']['harness']='claude';self.registry.write_text(canonical(self.doc))
        file=self.config('claude');out=self.root/'inject.plan';before=file.read_bytes()
        command=['/node',str(pathlib.Path(interop.__file__).with_name('mcp_server.mjs')),'sdk']
        with patch('capreg.runtime.mcp_command',return_value=command):
            interop.plan(file,'claude',[self.registry],'test',self.sdk,None,out)
            value=json.loads(out.read_text());value['entry']['env']={'NODE_OPTIONS':'SYNTHETIC_INJECTION'};out.write_text(canonical(value))
            with self.assertRaises(RegistryError):interop.apply(out,digest(out),self.root/'never-applied')
        self.assertEqual(file.read_bytes(),before)

    def test_foreground_watcher_runs_only_when_explicit_and_stops_in_fixture(self):
        import subprocess,sys,time
        file=self.config('claude');state=self.root/'serve-state';queue=self.root/'serve-queue'
        watch.init(state,[{'path':str(file),'harness':'claude'}],queue)
        process=subprocess.Popen([sys.executable,'-m','capreg','--config',str(self.registry),'watch-serve','--state',str(state),'--interval','1'],cwd=pathlib.Path(__file__).resolve().parents[1],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            self.config('claude',{'one':{'url':'https://example.invalid/mcp'}})
            deadline=time.monotonic()+6
            while time.monotonic()<deadline and not list(queue.glob('*.json')):time.sleep(.1)
            self.assertEqual(len(list(queue.glob('*.json'))),1)
        finally:
            process.terminate()
            try:process.communicate(timeout=3)
            except subprocess.TimeoutExpired:process.kill();process.communicate()
        self.assertIsNotNone(process.poll())

if __name__=='__main__':unittest.main()
