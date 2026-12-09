import base64
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from capreg.core import RegistryError
from capreg.credentials import identity_init
from capreg.nativecopy import copy_native,verify_native_copy

@unittest.skipUnless(shutil.which('age'),'official age required')
class NativeCopy(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name).resolve();self.home=self.root/'home';(self.home/'.codex').mkdir(parents=True);(self.home/'src').mkdir()
        self.config=self.home/'.codex/config.toml';self.entry=self.home/'src/runner.py';self.entry.write_text('print("fixture")\n')
        self.secret='NONSECRET-INLINE-CONFIG-SENTINEL';self.auth='NONSECRET-NATIVE-AUTH-MUST-NOT-BE-READ'
        self.config.write_text('[mcp_servers.fixture]\ncommand="python3"\nargs='+json.dumps([str(self.entry),'--token',self.secret])+'\nenv={API_KEY="'+self.secret+'"}\n[plugins."fixture@market"]\nenabled=false\n')
        (self.home/'.codex/auth.json').write_text(self.auth)
        manifest=self.home/'.codex/plugins/cache/market/fixture/1.0/.codex-plugin/plugin.json';manifest.parent.mkdir(parents=True);manifest.write_text(json.dumps({'name':'fixture','version':'1.0','unknown-secret':self.secret}))
        self.identity=self.root/'key';identity_init(self.identity);self.out=self.root/'copy'
    def copy(self):return copy_native(self.config,self.out,self.identity,home=self.home)
    def test_copy_verify_sources_unchanged_no_auth_migration(self):
        before=self.config.read_bytes();result=self.copy();self.assertEqual(self.config.read_bytes(),before);self.assertFalse(result['activated']);self.assertFalse(result['authStoresRead'])
        self.assertTrue(verify_native_copy(self.out,self.identity)['verified'])
        plain=(self.out/'registry-copy.json').read_text()+(self.out/'copy-report.json').read_text();self.assertNotIn(self.secret,plain);self.assertNotIn(self.auth,plain)
        registry=json.loads((self.out/'registry-copy.json').read_text());self.assertFalse(registry['capabilities']['plugin.fixture@market']['enabled'])
        payload=json.loads(subprocess.check_output(['age','--decrypt','--identity',str(self.identity),str(self.out/'native-local-recovery.age')],stderr=subprocess.DEVNULL))
        sources=[r['source'] for r in payload['records']];self.assertNotIn(str(self.home/'.codex/auth.json'),sources)
        copied=next(r for r in payload['records'] if r['source']==str(self.config));self.assertEqual(base64.b64decode(copied['bytes']),before)
    def test_sidecar_registry_and_report_rebinding_refused(self):
        self.copy();p=self.out/'registry-copy.json';original=p.read_text();d=json.loads(original);d['capabilities']['mcp.fixture']['title']='different';p.write_text(json.dumps(d))
        with self.assertRaises(RegistryError):verify_native_copy(self.out,self.identity)
        p.write_text(original);p=self.out/'copy-report.json';d=json.loads(p.read_text());d['configSha256']='0'*64;p.write_text(json.dumps(d))
        with self.assertRaises(RegistryError):verify_native_copy(self.out,self.identity)
    def test_codex_source_output_refused(self):
        self.out=self.home/'.codex/new-copy'
        with self.assertRaises(RegistryError):self.copy()
        self.assertFalse(self.out.exists())
    def test_native_cache_aliases_deduplicated(self):
        original=self.home/'.codex/plugins/cache/market/fixture/1.0/.codex-plugin/plugin.json'
        alias=self.home/'.codex/plugins/cache/market/fixture/2.0/.codex-plugin/plugin.json';alias.parent.mkdir(parents=True);alias.symlink_to(original)
        self.copy();self.assertTrue(verify_native_copy(self.out,self.identity)['verified'])
        report=json.loads((self.out/'copy-report.json').read_text());self.assertEqual(len(report['copiedPluginManifests']),1)
    def test_existing_destination_preserved(self):
        self.out.mkdir();(self.out/'keep').write_text('preserve')
        with self.assertRaises(RegistryError):self.copy()
        self.assertEqual((self.out/'keep').read_text(),'preserve')
    def test_symlink_to_auth_store_refused(self):
        self.config.unlink();self.config.symlink_to(self.home/'.codex/auth.json')
        with self.assertRaises(RegistryError):self.copy()
        self.assertFalse(self.out.exists())
    def test_source_change_during_copy_refused(self):
        real=subprocess.run
        def change(*args,**kwargs):
            result=real(*args,**kwargs)
            if '--encrypt' in args[0]:self.config.write_text('# changed concurrently\n')
            return result
        with patch('capreg.nativecopy.subprocess.run',side_effect=change):
            with self.assertRaises(RegistryError):self.copy()
        self.assertFalse(self.out.exists())
    def test_tampered_archive_refused(self):
        self.copy();p=self.out/'native-local-recovery.age';data=p.read_bytes();p.write_bytes(data[:-1]+bytes([data[-1]^1]))
        with self.assertRaises(RegistryError):verify_native_copy(self.out,self.identity)

if __name__=='__main__':unittest.main()
