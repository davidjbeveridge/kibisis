"""Catalog/proposal/operator boundaries through real runtime and CLI entry points."""
from copy import deepcopy
import json,os,pathlib,subprocess,sys,tempfile,unittest
from unittest.mock import patch
from capreg.core import RegistryError,canonical,resolve,load
from capreg.runtime import call_tool
from capreg.managed import initialize,fingerprint
from capreg.operations import digest
from capreg import proposals,reconcile
from capreg.peers import portable_layer,init_peer,put_layer,export_peer,seed_peer
ROOT=pathlib.Path(__file__).resolve().parents[1]
def document():
    e={'kind':'mcp','title':'Synthetic editor integration','portability':'portable',
       'provenance':{'source':'fixture','method':'reviewed'},'discoverable':True,'runtimeScope':'host-local',
       'tools':['fixture_read'],'setup':{'vendor':'Synthetic editor','documentation':['https://vendor.example/docs'],
       'steps':['verify-provenance','bind-local-endpoint','review-tools','activate-locally'],'recipe':'synthetic-http-v1'}}
    return {'schemaVersion':1,'layer':'global','capabilities':{'mcp.synthetic':e},
            'profiles':{'test':{'harness':'opencode','approvedInstalled':True,'expose':[],'catalogAccess':True,'canPropose':True}}}
class CatalogWorkflow(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name).resolve();self.file=self.root/'global.json'
        self.doc=document();self.file.write_text(canonical(self.doc))
        self.queue=self.root/'proposals';self.state=self.root/'machine.json';initialize(self.state)
        self.env=patch.dict(os.environ,{'CAPREG_MACHINE_STATE':str(self.state),'CAPREG_PROPOSAL_DIR':str(self.queue)});self.env.start();self.addCleanup(self.env.stop)
    def test_uninstalled_catalog_has_setup_but_cannot_execute_or_leak_bindings(self):
        e=self.doc['capabilities']['mcp.synthetic'];e.update(url='http://127.0.0.1:1234/mcp',secretRefs={'bearer':'env:PRIVATE_REFERENCE'},upstreamIdentity='PRIVATE_ACCOUNT')
        rows=call_tool(self.doc,'test','catalog_describe',{'id':'mcp.synthetic'})
        text=canonical(rows)
        self.assertEqual(rows['entries'][0]['localReadiness'],'needs-local-review')
        self.assertFalse(rows['entries'][0]['callable'])
        for v in ('127.0.0.1','PRIVATE_REFERENCE','PRIVATE_ACCOUNT','PRIVATE_SOURCE_SENTINEL','secretRefs'):
            self.assertNotIn(v,text)
        with self.assertRaises(RegistryError):call_tool(self.doc,'test','upstream_call',{'id':'mcp.synthetic','tool':'fixture_read','arguments':{}})
    def test_discovery_is_explicit_and_eligible_only(self):
        self.doc['capabilities']['mcp.hidden']=deepcopy(self.doc['capabilities']['mcp.synthetic'])
        self.doc['capabilities']['mcp.hidden']['discoverable']=False
        self.assertEqual(len(call_tool(self.doc,'test','catalog_search',{})['entries']),1)
        with self.assertRaises(RegistryError):call_tool(self.doc,'test','catalog_describe',{'id':'mcp.hidden'})
        self.doc['profiles']['test']['catalogAccess']=False
        with self.assertRaises(RegistryError):call_tool(self.doc,'test','catalog_search',{})
    def entry(self,title='New setup'):
        return {'kind':'mcp','title':title,'portability':'portable','setup':{'vendor':'Fixture','steps':['manual-vendor-setup']}}
    def test_stage_then_review_apply_sync_and_rollback_without_approval(self):
        before=self.state.read_bytes();original=self.file.read_bytes()
        staged=call_tool(self.doc,'test','catalog_propose',{'id':'mcp.added','entry':self.entry()})
        self.assertEqual(self.file.read_bytes(),original);self.assertEqual(self.state.read_bytes(),before)
        self.assertNotIn(str(self.root),canonical(staged))
        out=self.root/'review.json'
        proposals.review([self.file],self.file,self.queue,staged['proposalId'],staged['proposalSha256'],'David',out)
        applied=reconcile.apply(out,digest(out))
        result=load(self.file);self.assertEqual(result['profiles'],self.doc['profiles'])
        self.assertEqual(self.state.read_bytes(),before)
        self.assertFalse(call_tool(result,'test','catalog_describe',{'id':'mcp.added'})['entries'][0]['callable'])
        peer=self.root/'peer';init_peer(peer,'Fixture');put_layer(peer,'global',self.file)
        bundle=self.root/'peer.bundle';export_peer(peer,bundle);other=self.root/'other';seed_peer(other,bundle,'Other')
        remote=resolve([load(other/'layers/global.json')])
        self.assertEqual(len(call_tool(remote,'test','catalog_search',{})['entries']),2)
        with self.assertRaises(RegistryError):call_tool(remote,'test','upstream_call',{'id':'mcp.added','tool':'fixture_read','arguments':{}})
        reconcile.rollback([self.file],self.file,applied['backup'],digest(self.file))
        self.assertEqual(self.file.read_bytes(),original)
    def test_untrusted_executable_private_grant_fields_and_apply_are_rejected(self):
        for field,value in [('command','/usr/bin/true'),('args',['anything']),('url','https://secret.example/mcp'),('secretRefs',{'x':'secret'}),('owner','attacker'),('enabled',True),('profiles',{})]:
            with self.subTest(field=field),self.assertRaises(RegistryError):
                call_tool(self.doc,'test','catalog_propose',{'id':'mcp.bad','entry':{**self.entry(),field:value}})
        for name in ['reconcile_apply','local_activate','install_fixture','harness_apply']:
            with self.assertRaises(RegistryError):call_tool(self.doc,'test',name,{})
        self.doc['profiles']['test']['canPropose']=False
        with self.assertRaises(RegistryError):call_tool(self.doc,'test','catalog_propose',{'id':'mcp.bad','entry':self.entry()})
    def test_hash_tamper_stale_proposal_and_owner_conflict(self):
        staged=call_tool(self.doc,'test','catalog_propose',{'id':'mcp.added','entry':self.entry()})
        with self.assertRaises(RegistryError):
            proposals.review([self.file],self.file,self.queue,staged['proposalId'],'0'*64,'David',self.root/'bad.json')
        changed=load(self.file);changed['capabilities']['mcp.added']=deepcopy(changed['capabilities']['mcp.synthetic']);self.file.write_text(canonical(changed))
        with self.assertRaises(RegistryError):
            proposals.review([self.file],self.file,self.queue,staged['proposalId'],staged['proposalSha256'],'David',self.root/'stale.json')
    def test_cli_catalog_and_proposal_do_not_mutate_registry(self):
        r=subprocess.run([sys.executable,'-m','capreg','--config',str(self.file),'catalog-search','--profile','test'],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(r.stdout)['entries'][0]['id'],'mcp.synthetic')
        entry=self.root/'entry.json';entry.write_text(json.dumps(self.entry()))
        r=subprocess.run([sys.executable,'-m','capreg','--config',str(self.file),'proposal-stage','--profile','test','--id','mcp.cli','--entry',str(entry)],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(r.stdout)['status'],'staged-for-review')
        self.assertEqual(load(self.file)['capabilities'],self.doc['capabilities'])
    def test_loopback_binding_is_removed_by_peer_projection(self):
        d=deepcopy(self.doc);d['capabilities']['mcp.synthetic']['url']='http://127.0.0.1:12345/mcp'
        self.file.write_text(canonical(d));projected,removed=portable_layer(self.file)
        self.assertNotIn('url',projected['capabilities']['mcp.synthetic'])
        self.assertIn({'id':'mcp.synthetic','field':'url'},removed)
if __name__=='__main__':unittest.main()
