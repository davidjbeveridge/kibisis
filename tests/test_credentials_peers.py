import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError,canonical,resolve
from capreg.credentials import identity_init,export_credentials,check_credentials,credential_exec,backup_ciphertext
from capreg.peers import init_peer,put_layer,export_peer,seed_peer,import_peer,preview_peer,merge_peer,portable_layer


def registry():
    p={'source':'test','method':'explicit'}
    return resolve([{'schemaVersion':1,'layer':'global','capabilities':{
        'provider.test':{'kind':'provider','title':'test','portability':'portable','provenance':p,
                         'auth':'reference','accountScope':'project:test','endpoint':'https://example.com/v1',
                         'secretRefs':{'apiKey':'env:CAPREG_SENTINEL_KEY'},'credentialStatus':'configured'}}}])


@unittest.skipUnless(shutil.which('age') and shutil.which('age-keygen'),'official age installation required')
class Credentials(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.key=self.root/'identity';self.recipient=identity_init(self.key)['recipient'];self.doc=registry()
        self.archive=self.root/'vault.age';self.sentinel='NONSECRET-SENTINEL-DO-NOT-USE'
    def export(self,recipients=None):
        return export_credentials(self.doc,['provider.test'],'project:test',recipients or [self.recipient],self.archive,{'CAPREG_SENTINEL_KEY':self.sentinel})
    def test_encrypted_roundtrip_no_plaintext(self):
        evidence=self.export();self.assertNotIn(self.sentinel,self.archive.read_bytes().decode(errors='replace'))
        self.assertEqual(self.archive.stat().st_mode&0o777,0o600)
        self.assertTrue(check_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key)['verified'])
        self.assertNotIn(self.sentinel,canonical(evidence))
    def test_wrong_key_and_tamper_refused(self):
        self.export();other=self.root/'other';identity_init(other)
        with self.assertRaises(RegistryError):check_credentials(self.doc,['provider.test'],'project:test',self.archive,other)
        data=self.archive.read_bytes();self.archive.write_bytes(data[:-8]+bytes(x^1 for x in data[-8:]))
        with self.assertRaises(RegistryError):check_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key)
    def test_multiple_peers_decrypt_independently(self):
        other=self.root/'peer';recipient=identity_init(other)['recipient'];self.export([self.recipient,recipient])
        self.assertTrue(check_credentials(self.doc,['provider.test'],'project:test',self.archive,other)['verified'])
    def test_scope_and_account_rebinding_refused(self):
        self.export()
        with self.assertRaises(RegistryError):check_credentials(self.doc,['provider.test'],'global',self.archive,self.key)
        self.doc['capabilities']['provider.test']['endpoint']='https://different.example/v1'
        with self.assertRaises(RegistryError):check_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key)
    def test_unselected_cross_account_alias_refused(self):
        import copy
        other=copy.deepcopy(self.doc['capabilities']['provider.test']);other['accountScope']='global'
        self.doc['capabilities']['provider.other']=other
        with self.assertRaises(RegistryError):self.export()
    def test_native_and_missing_sources_refused(self):
        with self.assertRaises(RegistryError):export_credentials(self.doc,['provider.test'],'project:test',[self.recipient],self.archive,{})
        self.doc['capabilities']['provider.test']['portability']='native-only';self.doc['capabilities']['provider.test']['nativeHarness']='codex'
        with self.assertRaises(RegistryError):self.export()
        self.assertFalse(self.archive.exists())
    def test_existing_archive_never_overwritten(self):
        self.export();before=self.archive.read_bytes()
        with self.assertRaises(FileExistsError):self.export()
        self.assertEqual(before,self.archive.read_bytes())
    def test_identity_and_ciphertext_refused_inside_git(self):
        repo=self.root/'repo';repo.mkdir();(repo/'.git').mkdir()
        with self.assertRaises(RegistryError):identity_init(repo/'private-key')
        with self.assertRaises(RegistryError):export_credentials(self.doc,['provider.test'],'project:test',[self.recipient],repo/'vault.age',{'CAPREG_SENTINEL_KEY':self.sentinel})
    def test_verified_import_is_idempotent_and_conflict_preserving(self):
        from capreg.credentials import import_credentials
        self.export();target=self.root/'imported.age'
        a=import_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key,target)
        self.assertTrue(a['changed']);self.assertFalse(import_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key,target)['changed'])
        original=target.read_bytes();self.archive=self.root/'new-export.age';self.export()
        with self.assertRaises(RegistryError):import_credentials(self.doc,['provider.test'],'project:test',self.archive,self.key,target)
        self.assertEqual(target.read_bytes(),original)
    def test_backup_ciphertext_only(self):
        self.export();backup=self.root/'backup.age';backup_ciphertext(self.archive,backup)
        self.assertEqual(self.archive.read_bytes(),backup.read_bytes())
        plain=self.root/'plain';plain.write_text(self.sentinel)
        with self.assertRaises(RegistryError):backup_ciphertext(plain,self.root/'bad.age')
    def test_scoped_exec_suppresses_secret_output(self):
        self.export();out=credential_exec(self.doc,['provider.test'],'project:test',self.archive,self.key,[sys.executable,'-c','import os;print(os.environ["CAPREG_SENTINEL_KEY"]);assert os.environ["CAPREG_SENTINEL_KEY"].startswith("NONSECRET-")'])
        self.assertEqual(out['exitCode'],0);self.assertNotIn(self.sentinel,canonical(out))
    def test_credential_existing_environment_not_replaced(self):
        self.export();from unittest.mock import patch
        with patch.dict(os.environ,{'CAPREG_SENTINEL_KEY':'different'}):
            with self.assertRaises(RegistryError):credential_exec(self.doc,['provider.test'],'project:test',self.archive,self.key,[sys.executable,'--version'])


class Peers(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.a=self.root/'a';self.b=self.root/'b';self.source=self.root/'global.json';self.source.write_text(canonical(registry()))
        init_peer(self.a,'peer-a');put_layer(self.a,'global',self.source)
        self.bundle=self.root/'initial.bundle';export_peer(self.a,self.bundle);seed_peer(self.b,self.bundle,'peer-b')
    def put(self,repo,label,title):
        d=registry();d['capabilities']['provider.test']['title']=title;p=self.root/(label+'-source.json');p.write_text(canonical(d));return put_layer(repo,label,p)
    def exchange(self,source,dest,name):
        bundle=self.root/(name+'.bundle');export_peer(source,bundle);import_peer(dest,bundle,name);return preview_peer(dest,name)
    def test_symmetric_disjoint_changes_merge(self):
        self.put(self.a,'project-a','A');self.put(self.b,'project-b','B')
        plan=self.exchange(self.a,self.b,'a');self.assertTrue(plan['mergeable']);merge_peer(self.b,'a',plan['head'],plan['incoming'])
        plan=self.exchange(self.b,self.a,'b');merge_peer(self.a,'b',plan['head'],plan['incoming'])
        for repo in (self.a,self.b):self.assertTrue((repo/'layers/project-a.json').is_file());self.assertTrue((repo/'layers/project-b.json').is_file())
    def test_conflict_does_not_change_working_files(self):
        self.put(self.a,'global','A');self.put(self.b,'global','B');before=(self.b/'layers/global.json').read_bytes()
        plan=self.exchange(self.a,self.b,'a');self.assertFalse(plan['mergeable']);self.assertEqual(plan['conflicts'],['layers/global.json'])
        with self.assertRaises(RegistryError):merge_peer(self.b,'a',plan['head'],plan['incoming'])
        self.assertEqual(before,(self.b/'layers/global.json').read_bytes())
    def test_stale_preview_refused(self):
        self.put(self.a,'new','A');plan=self.exchange(self.a,self.b,'a');self.put(self.b,'local','B')
        with self.assertRaises(RegistryError):merge_peer(self.b,'a',plan['head'],plan['incoming'])
    def test_dirty_tree_refused(self):
        (self.a/'untracked').write_text('preserve')
        with self.assertRaises(RegistryError):export_peer(self.a,self.root/'bad.bundle')
    def test_machine_layer_refused_and_runtime_fields_removed(self):
        p=self.root/'machine.json';p.write_text(canonical({'schemaVersion':1,'layer':'machine','capabilities':{}}))
        with self.assertRaises(RegistryError):portable_layer(p)
        d=registry();e=d['capabilities']['provider.test'];e['locator']='/private/machine';e['cwd']='/private';self.source.write_text(canonical(d))
        projected,omissions=portable_layer(self.source);self.assertNotIn('locator',projected['capabilities']['provider.test']);self.assertTrue(omissions)
    def test_unsafe_history_cannot_be_exported(self):
        p=self.a/'credential.txt';p.write_text('nonsecret-sentinel')
        def git(*args):subprocess.run(['git','-C',str(self.a),'-c','user.name=Test','-c','user.email=test@localhost',*args],capture_output=True,check=True)
        git('add','credential.txt');git('commit','-m','unacceptable');git('rm','credential.txt');git('commit','-m','removed')
        with self.assertRaises(RegistryError):export_peer(self.a,self.root/'bad.bundle')
    def test_split_inventory_restores_local_bindings(self):
        from capreg.peers import split_layers
        from capreg.core import load
        d=registry();e=d['capabilities']['provider.test'];e['locator']='/private/machine';e['cwd']='/private';self.source.write_text(canonical(d))
        shared=self.root/'shared.json';machine=self.root/'machine.json';split_layers(self.source,shared,machine)
        self.assertNotIn('cwd',load(shared)['capabilities']['provider.test'])
        restored=resolve([load(shared),load(machine)])
        self.assertEqual(restored['capabilities'],d['capabilities'])
        self.assertEqual(restored.get('defaults',{}),d.get('defaults',{}))
    def test_off_main_and_detached_operations_refused(self):
        subprocess.run(['git','-C',str(self.a),'checkout','-b','scratch'],capture_output=True,check=True)
        with self.assertRaises(RegistryError):export_peer(self.a,self.root/'off-main.bundle')
        with self.assertRaises(RegistryError):put_layer(self.a,'global',self.source)
        subprocess.run(['git','-C',str(self.a),'checkout','--detach','HEAD'],capture_output=True,check=True)
        with self.assertRaises(RegistryError):export_peer(self.a,self.root/'detached.bundle')
    def test_project_credential_identity_preserved(self):
        d=json.loads((self.b/'layers/global.json').read_text());e=d['capabilities']['provider.test'];self.assertEqual(e['accountScope'],'project:test');self.assertEqual(e['secretRefs'],{'apiKey':'env:CAPREG_SENTINEL_KEY'})


class CredentialClientIntegration(unittest.TestCase):
    def document(self,endpoint):
        d=registry();provider=d['capabilities']['provider.test'];provider.update(endpoint=endpoint,protocol='openai',wireApi='responses')
        p={'source':'test','method':'explicit'}
        d['capabilities']['model.test']={'kind':'model','title':'model','portability':'portable','provenance':p,'provider':'provider.test','remoteId':'registry-test'}
        d['capabilities']['route.test']={'kind':'route','title':'route','portability':'portable','provenance':p,'provider':'provider.test','model':'model.test'}
        d['defaults']={'project:test':'route.test'};d['profiles']={'opencode':{'harness':'opencode','expose':[]},'codex':{'harness':'codex','expose':[]}}
        return d
    def test_inference_env_key_local_server_and_scope(self):
        from capreg.operations import inference
        with patch('urllib.request.build_opener',side_effect=AssertionError('must not contact inference')):
            for stream in (False,True):
                with self.assertRaisesRegex(RegistryError,'retired'):
                    inference(self.document('https://example.com/v1'),'synthetic',project='test',stream=stream)

    def test_clients_use_reference_not_value(self):
        from capreg.clients import opencode_config,codex_local_args
        doc=self.document('https://example.com/v1')
        with patch.dict(os.environ,{},clear=True),patch('capreg.clients.mcp_command',return_value=['node','adapter']):
            config=opencode_config(doc,[],'opencode','unused',project='test')
            args=codex_local_args(doc,[],'codex','unused',project='test')
        self.assertNotIn('provider',config)
        for value in ('NONSECRET-KEY','CAPREG_SENTINEL_KEY','https://example.com/v1','model_provider','--model'):
            self.assertNotIn(value,canonical(config)+' '.join(args))

    def test_codex_reference_does_not_switch_wire_protocol(self):
        from capreg.clients import codex_local_args
        doc=self.document('https://example.com/v1')
        doc['capabilities']['provider.test']['wireApi']='chat-completions'
        with patch('capreg.clients.mcp_command',return_value=['node','adapter']):
            args=codex_local_args(doc,[],'codex','unused',project='test')
        self.assertNotIn('wire_api',' '.join(args))

    def test_authenticated_cross_origin_redirect_refused(self):
        from http.server import BaseHTTPRequestHandler,HTTPServer
        import threading
        from unittest.mock import patch
        from capreg.operations import inference
        reached=[]
        class Sink(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):reached.append(True);self.send_response(200);self.end_headers()
            do_POST=do_GET
        sink=HTTPServer(('127.0.0.1',0),Sink)
        class Redirect(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                self.send_response(302);self.send_header('Location','http://127.0.0.1:'+str(sink.server_port)+'/steal');self.end_headers()
        redirect=HTTPServer(('127.0.0.1',0),Redirect)
        threads=[threading.Thread(target=s.serve_forever,daemon=True) for s in (sink,redirect)]
        for t in threads:t.start()
        try:
            d=self.document('http://127.0.0.1:'+str(redirect.server_port)+'/v1')
            with patch.dict(os.environ,{'CAPREG_SENTINEL_KEY':'NONSECRET-KEY'}):
                with self.assertRaises(RegistryError):inference(d,'test',project='test')
            self.assertEqual(reached,[])
        finally:
            for server in (sink,redirect):server.shutdown();server.server_close()
            for t in threads:t.join()

if __name__=='__main__':unittest.main()
