"""Inference ownership regressions: no model requests, credentials or live profiles."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
import warnings
from unittest.mock import patch

from capreg.clients import opencode_config, codex_local_args, merge_capability_config, run_client
from capreg.core import RegistryError, canonical, plan
from capreg.inference_boundary import legacy_warnings
from capreg.operations import digest, edit_registry
from capreg import reconcile
from capreg.runtime import call_tool, codex_command
from test_operations import doc


class InferenceSeparation(unittest.TestCase):
    def test_both_generations_and_paperclip_ignore_legacy_missing_credentials(self):
        for harness in ('opencode', 'paperclip'):
            for major in (1, 2):
                with self.subTest(harness=harness, major=major):
                    d=doc();d['profiles']['test']['harness']=harness
                    d['capabilities']['provider.local'].update(auth='reference',credentialStatus='missing',
                        secretRefs={'apiKey':'env:UNAVAILABLE_INFERENCE_SECRET'})
                    d['capabilities']['model.local']['remoteId']='PRIVATE_MODEL_SENTINEL'
                    d['capabilities']['provider.local']['endpoint']='https://inference-sentinel.invalid/v1'
                    d['defaults']['project:legacy']='route.local'
                    before=canonical(d)
                    with patch.dict(os.environ,{},clear=True), patch('capreg.clients.mcp_command',return_value=['node','fixture']), warnings.catch_warnings(record=True) as notes:
                        warnings.simplefilter('always')
                        generated=opencode_config(d,[],'test','sdk',major=major)
                    for key in ('model','small_model','provider','providers','agents'):
                        self.assertNotIn(key,generated)
                    output=canonical(generated)+' '.join(str(n.message) for n in notes)
                    for value in ('PRIVATE_MODEL_SENTINEL','inference-sentinel','UNAVAILABLE_INFERENCE_SECRET'):
                        self.assertNotIn(value,output)
                    self.assertTrue(notes)
                    self.assertEqual(canonical(d),before)

    def test_capability_only_document_needs_no_route(self):
        d=doc();d['capabilities']={k:v for k,v in d['capabilities'].items() if v['kind']=='cli'};d.pop('defaults')
        with patch('capreg.clients.mcp_command',return_value=['node','fixture']):
            for major in (1,2):
                self.assertIn('mcp',opencode_config(d,[],'test','sdk',major=major))
        self.assertEqual(legacy_warnings(d),[])
        self.assertEqual(call_tool(d,'test','capability_execute',{'id':'cli.python','operation':'sum'})['stdout'],'42\n')

    def test_codex_preserves_native_inference_and_never_selects_model(self):
        d=doc();d['profiles']['test']['harness']='codex'
        with patch('capreg.clients.mcp_command',return_value=['node','fixture']),patch('capreg.runtime.mcp_command',return_value=['node','fixture']):
            args=codex_local_args(d,[],'test','sdk')
            command=codex_command([],'test','sdk',codex='/codex')
            with self.assertRaisesRegex(RegistryError,'retired'):
                codex_command([],'test','sdk',codex='/codex',model='legacy')
        for forbidden in ('--model','--ignore-user-config','model_provider','base_url','env_key'):
            self.assertNotIn(forbidden,' '.join(args+command))
        self.assertIn('mcp_servers.capability_registry',' '.join(args))

    def test_native_operator_settings_merge_without_changing_input_or_generated_fragment(self):
        for major in (1,2):
            with self.subTest(major=major):
                previous={'model':'operator/model','provider':{'native':{'options':{'baseURL':'https://operator.invalid/v1','apiKey':'{env:OPERATOR_KEY}'}}},
                          'providers':{'native-v2':{'settings':{'baseURL':'https://operator-v2.invalid/v1'}}},
                          'agents':{'title':{'model':'operator/title'}},'small_model':'operator/small'}
                original=deepcopy(previous)
                with patch('capreg.clients.mcp_command',return_value=['node','fixture']):
                    generated=opencode_config(doc(),[],'test','sdk',major=major)
                fragment=deepcopy(generated)
                result=merge_capability_config(previous,generated,major)
                for key,value in original.items():self.assertEqual(result[key],value)
                self.assertEqual(previous,original);self.assertEqual(generated,fragment)

    def test_invocation_helper_preserves_operator_provider_namespace(self):
        inline={'model':'owned/model','provider':{'capreg':{'options':{'baseURL':'https://owned.invalid/v1'}}}}
        with patch.dict(os.environ,{'OPENCODE_CONFIG_CONTENT':json.dumps(inline)}),patch('capreg.clients.mcp_command',return_value=['node','fixture']),patch('subprocess.call',return_value=0) as run:
            run_client(doc(),[],'test','sdk','opencode',[],executable='/missing-fixture-client')
        emitted=json.loads(run.call_args.kwargs['env']['OPENCODE_CONFIG_CONTENT'])
        self.assertEqual(emitted['model'],inline['model']);self.assertEqual(emitted['provider'],inline['provider'])

    def test_mcp_local_and_remote_endpoints_and_auth_references_remain_capabilities(self):
        d=doc();p={'source':'fixture','method':'reviewed'}
        for key,extra in [('mcp.local',{'command':'node','args':['fixture.mjs']}),('mcp.remote',{'url':'https://connector.invalid/mcp','secretRefs':{'bearer':'env:CONNECTOR_TOKEN'}})]:
            d['capabilities'][key]={'kind':'mcp','title':'Fixture MCP','portability':'portable','provenance':p,**extra}
            d['profiles']['test']['expose'].append(key)
        d['profiles']['test']['harness']='codex'
        before=canonical(d);out=plan(d,'codex','test')
        self.assertEqual(out['mcpServers']['mcp.local']['args'],['fixture.mjs'])
        self.assertEqual(out['mcpServers']['mcp.remote'],{'url':'https://connector.invalid/mcp','bearer_token_env_var':'CONNECTOR_TOKEN'})
        self.assertIsNone(out['route']);self.assertTrue(out['warnings']);self.assertEqual(canonical(d),before)

    def test_reconciliation_retains_legacy_metadata_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();target=root/'registry.json';candidate=root/'candidate.json';out=root/'plan.json'
            d=doc();d.pop('resolution',None);target.write_text(canonical(d));original=target.read_bytes()
            entry={'kind':'mcp','title':'Remote connector','portability':'portable','provenance':{'source':'fixture','method':'reviewed'},'url':'https://connector.invalid/mcp','secretRefs':{'bearer':'env:CONNECTOR_TOKEN'}}
            candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'mcp.added':entry}}))
            reconcile.preview([target],target,candidate,'mcp.added','David',out)
            applied=reconcile.apply(out,digest(out));after=json.loads(target.read_text())
            self.assertEqual(after['defaults'],d['defaults'])
            for key in ('provider.local','model.local','route.local'):
                self.assertEqual(after['capabilities'][key],d['capabilities'][key])
            self.assertEqual(after['capabilities']['mcp.added']['url'],entry['url'])
            reconcile.rollback([target],target,applied['backup'],digest(target))
            self.assertEqual(target.read_bytes(),original)

    def test_legacy_default_edit_fails_without_writing_or_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'registry.json';p.write_text(canonical(doc()));before=p.read_bytes()
            with self.assertRaisesRegex(RegistryError,'retired'):
                edit_registry([p],p,scope='global',route_id='route.local')
            self.assertEqual(p.read_bytes(),before);self.assertEqual(len(list(p.parent.iterdir())),1)

    def test_retired_cli_has_actionable_value_free_error(self):
        import subprocess, sys
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'registry.json';p.write_text(canonical(doc()));before=p.read_bytes()
            result=subprocess.run([sys.executable,'-m','capreg','--config',str(p),'select-route','--target',str(p),'--scope','global','--id','route.local'],capture_output=True,text=True)
            self.assertEqual(result.returncode,2);self.assertIn('retired',result.stderr)
            self.assertNotIn('route.local',result.stderr);self.assertEqual(p.read_bytes(),before)


    def test_inference_candidate_cannot_enter_capability_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();target=root/'registry.json';candidate=root/'candidate.json';out=root/'plan.json'
            d=doc();target.write_text(canonical(d));before=target.read_bytes()
            for kind in ('provider','model','route'):
                ident=kind+'.local'
                candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{ident:d['capabilities'][ident]}}))
                with self.assertRaises(RegistryError):
                    reconcile.preview([target],target,candidate,ident,'David',out)
                self.assertFalse(out.exists());self.assertEqual(target.read_bytes(),before)



if __name__=='__main__':unittest.main()
