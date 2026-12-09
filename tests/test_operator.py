import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from capreg.core import RegistryError,canonical,load,resolve
from capreg.managed import approve,fingerprint,initialize
from capreg.operations import digest
from capreg import operator as op
from capreg import reconcile as rc
from capreg.status import bind_proof,client_status


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.ledger=self.root/'machine.json';initialize(self.ledger)
        skill=self.root/'SKILL.md';skill.write_text('# Shared fixture\nRead safely.\n')
        p={'source':'fixture','method':'reviewed'}
        self.entry={'kind':'skill','title':'Shared','portability':'portable','provenance':p,'locator':'file:'+str(skill)}
        caps={'skill.shared':self.entry,
              'provider.local':{'kind':'provider','title':'Local','portability':'portable','provenance':p,'auth':'none','accountScope':'global','protocol':'openai','endpoint':'http://127.0.0.1:12345/v1'},
              'model.local':{'kind':'model','title':'Fixture','portability':'portable','provenance':p,'provider':'provider.local','remoteId':'fixture'},
              'route.local':{'kind':'route','title':'Local','portability':'portable','provenance':p,'provider':'provider.local','model':'model.local'}}
        profiles={k:{'harness':k,'expose':[],'approvedInstalled':True} for k in ('paperclip','opencode','codex')}
        self.doc={'schemaVersion':1,'layer':'global','capabilities':caps,'profiles':profiles,'defaults':{'global':'route.local'}}
        self.registry=self.root/'global.json';self.registry.write_text(canonical(self.doc))
        approve(resolve([self.doc]),self.ledger,'skill.shared',['paperclip','opencode','codex'],'David',fingerprint(self.entry))
        sdk=self.root/'node_modules/@modelcontextprotocol/sdk'
        for name in ('server/mcp.js','server/stdio.js','client/index.js','client/stdio.js'):
            f=sdk/'dist/esm'/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_text('// fixture')
        zod=self.root/'node_modules/zod/index.js';zod.parent.mkdir();zod.write_text('// fixture')
        lanes=[]
        for name,client,major,version in [('paperclip-v1','paperclip',1,'1.19.5'),('opencode-v1','opencode',1,'1.19.5'),('opencode-v2','opencode',2,'2.3.2'),('codex','codex',1,'0.169.0')]:
            binary=self.root/name;binary.write_text('#!'+sys.executable+'\nprint('+repr(version)+')\n');binary.chmod(0o700)
            lanes.append({'name':name,'client':client,'profile':client,'executable':str(binary),'opencodeMajor':major,'toolOnly':True})
        self.spec={'schemaVersion':1,'owner':'David','configs':[str(self.registry)],'ledger':str(self.ledger),'sdk':str(sdk),'lanes':lanes}
        self.specfile=self.root/'spec.json';self.specfile.write_text(canonical(self.spec));self.destination=self.root/'prepared';self.plan=self.root/'plan.json'

    def preview(self):return op.plan(self.specfile,self.destination,self.plan)

    def apply(self):return op.apply(self.plan,digest(self.plan))

    def test_four_lane_preview_apply_idempotence_preserves_approvals_and_desired(self):
        before=(self.registry.read_bytes(),self.ledger.read_bytes())
        receipt=self.preview();value=json.loads(self.plan.read_text())
        self.assertFalse(self.destination.exists());self.assertEqual(len(value['lanes']),4)
        self.assertTrue(all(l['ready']==1 for l in value['lanes']))
        self.assertNotIn('secretValue',canonical(value));self.assertFalse(value['installsSoftware'])
        self.assertEqual(self.apply()['state'],'prepared');self.assertEqual(self.apply()['lanes'],4)
        self.assertEqual(before,(self.registry.read_bytes(),self.ledger.read_bytes()))
        status=op.audit(self.destination)
        self.assertTrue(all(r['verified']==0 and r['generated']==1 for r in status['lanes']))
        self.assertIn('Runner is not qualified',status['lanes'][0]['integration'])

    def test_plan_or_input_drift_refused_before_generation(self):
        self.preview()
        with self.assertRaises(RegistryError):op.apply(self.plan,'0'*64)
        self.doc['capabilities']['skill.shared']['title']='Changed after review';self.registry.write_text(canonical(self.doc))
        with self.assertRaises(RegistryError):self.apply()
        self.assertFalse(self.destination.exists())

    def test_resume_completed_lanes_without_overwrite(self):
        self.preview();real=op.prepare;calls=[]
        def stop_second(*args,**kwargs):
            calls.append(args[3])
            if len(calls)==2:raise RegistryError('fixture interruption')
            return real(*args,**kwargs)
        with patch.object(op,'prepare',side_effect=stop_second):
            with self.assertRaises(RegistryError):self.apply()
        self.assertEqual(len(json.loads((self.destination/'operator.json').read_text())['completed']),1)
        original=digest(self.destination/'paperclip-v1/start')
        self.assertEqual(self.apply()['lanes'],4);self.assertEqual(digest(self.destination/'paperclip-v1/start'),original)

    def test_completed_lane_edits_preserved_and_refused(self):
        self.preview();self.apply();f=self.destination/'opencode-v1/start';f.write_text('User edit')
        with self.assertRaises(RegistryError):self.apply()
        self.assertEqual(f.read_text(),'User edit')

    def test_spec_from_existing_setups_and_no_synced_operator_spec(self):
        self.preview();self.apply();out=self.root/'captured.json'
        op.spec_from_setups(['paperclip-v1='+str(self.destination/'paperclip-v1'),'opencode-v2='+str(self.destination/'opencode-v2')],out,'David')
        self.assertEqual(len(op.read_local(out)['lanes']),2)
        (self.root/'.git').mkdir()
        with self.assertRaises(RegistryError):op.read_local(out)

    def test_unsupported_major_or_exposure_profile_never_grants_trust(self):
        self.spec['lanes'][0]['opencodeMajor']=2;self.specfile.write_text(canonical(self.spec))
        with self.assertRaises(RegistryError):self.preview()
        self.assertFalse(self.destination.exists())
        self.spec['lanes'][0]['opencodeMajor']=1;self.specfile.write_text(canonical(self.spec))
        self.doc['profiles']['paperclip']['approvedInstalled']=False;self.registry.write_text(canonical(self.doc))
        with self.assertRaises(RegistryError):self.preview()

    def test_metadata_writeback_add_update_conflict_and_rollback(self):
        candidate=self.root/'candidate.json';plan=self.root/'writeback.json'
        entry=copy.deepcopy(self.entry);entry['title']='New installed skill'
        candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'skill.new':entry}}))
        original=self.registry.read_bytes();ledger=self.ledger.read_bytes()
        rc.preview([self.registry],self.registry,candidate,'skill.new','David',plan)
        self.assertNotIn('locator',json.loads(plan.read_text())['entry'])
        self.assertEqual(self.registry.read_bytes(),original)
        receipt=rc.apply(plan,digest(plan));after=load(self.registry)
        self.assertEqual(after['profiles'],self.doc['profiles']);self.assertNotIn('locator',after['capabilities']['skill.new'])
        self.assertEqual(self.ledger.read_bytes(),ledger);self.assertFalse(receipt['machineApproved'])
        second=self.root/'update.json';entry['title']='Reviewed change';candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'skill.new':entry}}))
        rc.preview([self.registry],self.registry,candidate,'skill.new','David',second)
        rc.apply(second,digest(second));self.assertEqual(load(self.registry)['capabilities']['skill.new']['title'],'Reviewed change')
        with self.assertRaises(RegistryError):rc.preview([self.registry],self.registry,candidate,'skill.new','Other',self.root/'steal.json')
        with self.assertRaises(RegistryError):rc.rollback([self.registry],self.registry,receipt['backup'],'0'*64)
        rc.rollback([self.registry],self.registry,receipt['backup'],digest(self.registry))
        self.assertEqual(self.registry.read_bytes(),original);self.assertEqual(self.ledger.read_bytes(),ledger)

    def test_writeback_candidate_change_refused(self):
        candidate=self.root/'candidate.json';plan=self.root/'writeback.json'
        candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'skill.new':self.entry}}))
        rc.preview([self.registry],self.registry,candidate,'skill.new','David',plan)
        candidate.write_text(candidate.read_text()+' ')
        with self.assertRaises(RegistryError):rc.apply(plan,digest(plan))

    def test_qualification_bound_to_harness_config_bytes_expiry_and_latest_result(self):
        self.preview();self.apply();setup=self.destination/'opencode-v1'
        m=json.loads((setup/'manifest.json').read_text());proof=self.root/'proof.json'
        raw={'verified':True,'entries':[{'id':'skill.shared','verified':True}]}
        proof.write_text(canonical(raw));self.assertEqual(client_status(setup,[proof])['verifiedCount'],0)
        now=int(time.time());proof.write_text(canonical(bind_proof(m,raw,'registry-transport',now)))
        status=client_status(setup,[proof]);self.assertEqual(status['verifiedCount'],0)
        self.assertTrue(next(r for r in status['entries'] if r['id']=='skill.shared')['transportVerified'])
        proof.write_text(canonical(bind_proof(m,raw,'native-harness',now)))
        self.assertEqual(client_status(setup,[proof])['verifiedCount'],1)
        self.assertEqual(client_status(setup)['verifiedCount'],1)
        self.assertEqual(client_status(self.destination/'opencode-v2',[proof])['verifiedCount'],0)
        self.assertEqual(client_status(self.destination/'paperclip-v1',[proof])['verifiedCount'],0)
        failed=self.root/'failure.json';failed.write_text(canonical(bind_proof(m,{'verified':False},'native-harness',now)))
        self.assertEqual(client_status(setup,[proof,failed])['verifiedCount'],0)
        malformed=self.root/'malformed.json';malformed.write_text('not JSON')
        self.assertEqual(client_status(setup,[proof,malformed])['verifiedCount'],0)
        self.assertEqual(client_status(setup)['qualificationState'],'unknown')
        expired=bind_proof(m,raw,'native-harness',now-3601);proof.write_text(canonical(expired))
        self.assertEqual(client_status(setup,[proof])['verifiedCount'],0)
        proof.write_text(canonical(bind_proof(m,raw,'native-harness',now)))
        self.doc['capabilities']['skill.shared']['title']='Changed';self.registry.write_text(canonical(self.doc))
        self.assertEqual(client_status(setup,[proof])['verifiedCount'],0)

    def test_smoke_rejects_unapproved_or_unbounded_requests_before_process(self):
        self.preview();self.apply();setup=self.destination/'opencode-v1';requests=self.root/'requests.json'
        for request in ({'name':'upstream_call','arguments':{'id':'unknown','tool':'write','arguments':{}},'assertion':'mcp-success'},
                        {'name':'capability_execute','arguments':{'id':'skill.shared','operation':'write','inputs':{}},'assertion':'git-head'}):
            requests.write_text(canonical([request]))
            with patch('subprocess.run') as run:
                with self.assertRaises(RegistryError):op.smoke(setup,requests,self.root/'proof-out.json')
                run.assert_not_called()

    def test_operator_runtime_pin_drift_blocks_launch_and_status(self):
        from capreg.managed import launch
        self.preview();self.apply();setup=self.destination/'opencode-v1'
        (Path(self.spec['sdk'])/'dist/esm/server/mcp.js').write_text('// changed after review')
        with patch('os.execve') as execute:
            with self.assertRaises(RegistryError):launch(setup/'manifest.json',['--version'])
            execute.assert_not_called()
        self.assertEqual(next(r for r in op.audit(self.destination)['lanes'] if r['lane']=='opencode-v1')['state'],'unknown')

    def test_real_sdk_smoke_is_transport_evidence_only(self):
        sdk=Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
        if not sdk.is_dir():self.skipTest('existing installed SDK unavailable')
        self.spec['sdk']=str(sdk);self.specfile.write_text(canonical(self.spec));self.preview();self.apply()
        requests=self.root/'read.json';requests.write_text(canonical([{'name':'skill_read','arguments':{'id':'skill.shared'},
                                             'assertion':'skill-sha256','expectedSha256':digest(self.entry['locator'][5:])}]))
        proof=self.root/'smoke-proof.json';result=op.smoke(self.destination/'opencode-v1',requests,proof)
        self.assertTrue(result['verified']);self.assertFalse(result['nativeHarnessVerified'])
        status=client_status(self.destination/'opencode-v1',[proof]);self.assertEqual(status['verifiedCount'],0)
        self.assertTrue(next(r for r in status['entries'] if r['id']=='skill.shared')['transportVerified'])
        self.assertNotIn('Read safely',proof.read_text())

    def test_diagnostics_do_not_echo_untrusted_exception_text(self):
        self.assertNotIn('secret-sentinel',canonical(op.diagnostic(RegistryError('secret-sentinel'))))
        self.assertEqual(op.diagnostic(RegistryError('existing reviewed ownership differs; no override'))['blocker'],'ownership-conflict')

    def test_installed_v_prefixed_version_is_supported(self):
        import subprocess
        with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'opencode v2.3.2\n','')):
            self.assertEqual(op.version_of('/fixture/opencode'),'2.3.2')

    def test_existing_smoke_receipt_prevents_duplicate_reads(self):
        out=self.root/'receipt.json';out.write_text('{}')
        with patch('subprocess.run') as run:
            with self.assertRaises(RegistryError):op.smoke('/missing/setup','/missing/requests',out)
            run.assert_not_called()

    def test_local_catalog_optin_generates_private_profile_and_metadata_route(self):
        from capreg import composio_catalog as c
        sdk=Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
        if not sdk.is_dir():self.skipTest('existing installed SDK unavailable')
        self.doc['capabilities']['model.local'].pop('remoteId');self.registry.write_text(canonical(self.doc))
        overlay=self.root/'routing.profile.json';overlay.write_text(canonical({'schemaVersion':1,'layer':'profile','capabilities':{'model.local':{'remoteId':'fixture'}}}))
        self.spec['configs'].append(str(overlay))
        self.spec['sdk']=str(sdk);self.specfile.write_text(canonical(self.spec));self.preview();self.apply()
        state=self.root/'catalog-state.json';state.write_text(canonical(c.snapshot({'reddit':{'toolkit':'reddit','toolCount':50,'catalogAvailable':True}},True)))
        spec=self.root/'catalog.spec.json'
        op.spec_from_setups(['catalog='+str(self.destination/'opencode-v1')],spec,'David',state)
        new=op.read_local(spec);self.assertIn('discovery',new)
        self.assertNotEqual(new['configs'],self.spec['configs']);self.assertNotIn('catalogAdapters',load(self.registry)['profiles']['opencode'])
        self.assertEqual(resolve([load(p) for p in new['configs']])['capabilities']['model.local']['remoteId'],'fixture')
        plan=self.root/'catalog.plan.json';out=self.root/'catalog-setup';op.plan(spec,out,plan);op.apply(plan,digest(plan))
        requests=self.root/'catalog-request.json';requests.write_text(canonical([{'name':'connector_catalog_search','arguments':{'query':'reddit'},'assertion':'catalog-metadata-only','expectedLinked':'unknown'}]))
        result=op.smoke(out/'catalog',requests,self.root/'catalog-proof.json');self.assertTrue(result['verified'])
        current=json.loads((out/'catalog/config.preview.json').read_text())
        self.assertEqual(current['mcp']['capability_registry']['environment']['CAPREG_COMPOSIO_STATE'],str(state))

    def test_agent_native_qualification_never_manufactures_a_composio_link(self):
        from capreg import composio_catalog as c
        from capreg.runtime import call_tool
        native={'kind':'connector','title':'Native fixture','portability':'portable','provenance':{'source':'fixture','method':'reviewed'},
                'connectorService':'reddit','url':'https://example.com/mcp','readOnly':True,'tools':['read_status']}
        self.doc['capabilities']['connector.native']=native
        self.doc['capabilities']['connector.composio.reddit']=c.catalog_entry('reddit',True,50,int(time.time())+900)
        self.doc['profiles']['opencode']['catalogAdapters']=['composio'];self.registry.write_text(canonical(self.doc))
        approve(resolve([self.doc]),self.ledger,'connector.native',['opencode'],'David',fingerprint(native))
        self.preview();self.apply();setup=self.destination/'opencode-v1';m=json.loads((setup/'manifest.json').read_text())
        proof=self.root/'native-proof.json';proof.write_text(canonical(bind_proof(m,{'verified':True,'entries':[{'id':'connector.native','verified':True}]},'native-harness')))
        client_status(setup,[proof])
        with patch.dict(os.environ,{'CAPREG_CLIENT_SETUP':str(setup),'CAPREG_MACHINE_STATE':str(self.ledger)}),patch.object(c,'runtime_observations',return_value=([],'protected-binding-required')):
            row=call_tool(resolve([self.doc]),'opencode','connector_catalog_search',{'query':'reddit'})['connectors'][0]
        self.assertEqual(row['linked'],'unknown');self.assertFalse(row['executionAdvertised'])
        self.assertTrue(row['actionableRoutes'][0]['approvedEnabled']);self.assertTrue(row['actionableRoutes'][0]['verifiedForHarness'])
        self.assertTrue(row['actionableRoutes'][0]['doesNotEstablishComposioLink'])
        with patch.dict(os.environ,{'CAPREG_CLIENT_SETUP':str(self.destination/'opencode-v2'),'CAPREG_MACHINE_STATE':str(self.ledger)}),patch.object(c,'runtime_observations',return_value=([],'protected-binding-required')):
            row=call_tool(resolve([self.doc]),'opencode','connector_catalog_search',{'query':'reddit'})['connectors'][0]
        self.assertFalse(row['actionableRoutes'][0]['verifiedForHarness'])
    def test_operator_proposal_queue_is_local_reference_and_does_not_grant_entries(self):
        self.spec['proposalQueue']=str(self.root/'proposal-queue');self.specfile.write_text(canonical(self.spec))
        before=self.ledger.read_bytes();self.preview();self.apply()
        for lane in self.spec['lanes']:
            m=json.loads((self.destination/lane['name']/'manifest.json').read_text())
            self.assertEqual(m['runtimeEnvRefs']['CAPREG_PROPOSAL_DIR'],self.spec['proposalQueue'])
        self.assertEqual(self.ledger.read_bytes(),before)


if __name__=='__main__':unittest.main()
