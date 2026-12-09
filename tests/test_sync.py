import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from capreg.core import RegistryError,canonical
from capreg.peers import init_peer,put_layer,export_peer,seed_peer,_git,peer_lock
from capreg.sync import local_exchange,sync_once,settings_load


class Sync(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name).resolve()
        self.a=self.root/'a';self.b=self.root/'b';self.ax=self.root/'ax';self.bx=self.root/'bx';self.source=self.root/'global.json'
        self.source.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{},'importPolicy':'base'}))
        init_peer(self.a,'alpha');put_layer(self.a,'global',self.source);export_peer(self.a,self.root/'seed.bundle');seed_peer(self.b,self.root/'seed.bundle','beta')
        self.settings=self.root/'sync.json';self.settings.write_text(canonical({'schemaVersion':1,'repo':str(self.a),'exchange':str(self.ax),'remoteHost':'trusted-peer','remoteRepo':str(self.b),'remoteExchange':str(self.bx),'remoteRoot':str(self.root),'remotePython':sys.executable,'remotePeer':'beta'}))
    def put(self,repo,label,value):
        p=self.root/(label+'-source.json');p.write_text(canonical({'schemaVersion':1,'layer':'profile','capabilities':{},'importPolicy':value}));put_layer(repo,label,p)
    def remote(self,settings,peer,incoming=None):return local_exchange(self.b,self.bx,peer,incoming)
    def copy(self,source,target):
        source=source.removeprefix('trusted-peer:');target=target.removeprefix('trusted-peer:');shutil.copyfile(source,target)
    def cycle(self):
        with patch('capreg.sync._remote',side_effect=self.remote),patch('capreg.sync._copy',side_effect=self.copy):return sync_once(self.settings)
    def head(self,repo):return _git(repo,'rev-parse','HEAD').stdout.strip()
    def test_automatic_disjoint_convergence(self):
        self.put(self.a,'alpha','alpha');self.put(self.b,'beta','beta')
        result=self.cycle();self.assertEqual(result['status'],'converged');self.assertEqual(self.head(self.a),self.head(self.b))
        self.assertTrue((self.a/'layers/beta.json').exists());self.assertTrue((self.b/'layers/alpha.json').exists())
        self.assertEqual(self.cycle()['status'],'converged')
    def test_local_dirty_preserved_no_network(self):
        p=self.a/'uncommitted';p.write_text('retain')
        with patch('capreg.sync._remote') as remote:
            result=sync_once(self.settings);self.assertEqual(result['status'],'local-dirty');remote.assert_not_called()
        self.assertEqual(p.read_text(),'retain')
    def test_remote_dirty_preserved(self):
        p=self.b/'uncommitted';p.write_text('retain');self.put(self.a,'alpha','A')
        result=self.cycle();self.assertEqual(result['status'],'remote-dirty');self.assertEqual(p.read_text(),'retain');self.assertFalse((self.b/'layers/alpha.json').exists())
    def test_conflict_preserves_both_working_trees(self):
        self.put(self.a,'global','alpha');self.put(self.b,'global','beta');a=(self.a/'layers/global.json').read_bytes();b=(self.b/'layers/global.json').read_bytes();head=self.head(self.a)
        result=self.cycle();self.assertEqual(result['status'],'conflict');self.assertEqual(result['conflicts'],['layers/global.json']);self.assertEqual(self.head(self.a),head)
        self.assertEqual((self.a/'layers/global.json').read_bytes(),a);self.assertEqual((self.b/'layers/global.json').read_bytes(),b)
    def test_offline_and_restart_retains_commits(self):
        self.put(self.a,'alpha','A');before=self.head(self.a)
        with patch('capreg.sync._remote',side_effect=RegistryError('offline')):result=sync_once(self.settings)
        self.assertEqual(result['status'],'blocked-or-offline');self.assertEqual(self.head(self.a),before)
        self.assertEqual(self.cycle()['status'],'converged')
    def test_interrupted_after_local_merge_restarts_safely(self):
        self.put(self.b,'beta','B')
        def broken_copy(source,target):
            if target.startswith('trusted-peer:'):raise RegistryError('interrupted upload')
            self.copy(source,target)
        with patch('capreg.sync._remote',side_effect=self.remote),patch('capreg.sync._copy',side_effect=broken_copy):result=sync_once(self.settings)
        self.assertEqual(result['status'],'blocked-or-offline');self.assertTrue((self.a/'layers/beta.json').exists())
        self.assertEqual(self.cycle()['status'],'converged');self.assertEqual(self.head(self.a),self.head(self.b))
    def test_busy_other_process_refused(self):
        code='from capreg.peers import peer_lock;import sys\nwith peer_lock(sys.argv[1]):\n print("locked",flush=True);sys.stdin.read()'
        proc=subprocess.Popen([sys.executable,'-c',code,str(self.a)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(),'locked')
            with self.assertRaises(RegistryError):local_exchange(self.a,self.ax,'beta')
        finally:proc.communicate('',timeout=5);proc.stdout.close()
    def test_off_main_error_replaces_previous_converged_status(self):
        self.assertEqual(self.cycle()['status'],'converged')
        subprocess.run(['git','-C',str(self.a),'checkout','-b','scratch'],capture_output=True,check=True)
        result=sync_once(self.settings);self.assertEqual(result['status'],'blocked-or-offline')
        self.assertEqual(json.loads((self.ax/'status.json').read_text())['status'],'blocked-or-offline')
    def test_invalid_settings_has_durable_fallback(self):
        self.settings.write_text('{invalid')
        result=sync_once(self.settings);self.assertEqual(result['status'],'blocked-or-offline')
        self.assertTrue((self.root/'sync-error.json').is_file())
    def test_wrong_json_settings_types_report_durably(self):
        self.settings.write_text('null')
        self.assertEqual(sync_once(self.settings)['status'],'blocked-or-offline')
        self.assertTrue((self.root/'sync-error.json').is_file())
    def test_settings_refuse_shell_host(self):
        d=json.loads(self.settings.read_text());d['remoteHost']='user@host;command';self.settings.write_text(canonical(d))
        with self.assertRaises(RegistryError):settings_load(self.settings)
    def test_native_codex_sync_paths_refused(self):
        d=json.loads(self.settings.read_text());d['repo']=str(self.root/'.codex/peer');self.settings.write_text(canonical(d))
        with self.assertRaises(RegistryError):settings_load(self.settings)
    def test_transport_never_enrolls_host_trust(self):
        from capreg.sync import _remote
        with patch('capreg.sync._transport',return_value=b'{"peer":"beta","status":"published"}') as transport:
            _remote(settings_load(self.settings),'alpha')
            argv=transport.call_args.args[0]
            self.assertIn('StrictHostKeyChecking=yes',argv);self.assertIn('UpdateHostKeys=no',argv)
    def test_remote_peer_identity_mismatch_rejected(self):
        from capreg.sync import _remote
        with patch('capreg.sync._transport',return_value=b'{"peer":"other","status":"published"}'):
            with self.assertRaises(RegistryError):_remote(settings_load(self.settings),'alpha')

if __name__=='__main__':unittest.main()
