from contextlib import chdir
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from capreg.core import RegistryError,canonical
from capreg.codexinstall import install,rollback,digest,server_entry

class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.config=self.root/'native/config.toml';self.config.parent.mkdir()
        self.original=b'model = "unchanged-native-model"\n[plugins.existing]\nenabled=false\n[mcp_servers.existing]\ncommand="/usr/bin/true"\n[model_providers.existing]\nname="retain"\n'
        self.config.write_bytes(self.original);self.config.chmod(0o600)
        self.source=self.root/'registry.json'
        self.source.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'cli.node':{'kind':'cli','title':'Node','portability':'portable','provenance':{'source':'fixture','method':'test'},'locator':'/usr/bin/true','versionProbe':True}},'profiles':{'codex-registry':{'harness':'codex','expose':['cli.node']}}}))
        self.backup=self.root/'recovery'
        self.entry={'command':'/usr/bin/true','args':['mcp_server.mjs'],'enabled_tools':['capability_search','cli_version','capability_execute'],'startup_timeout_sec':20,'tool_timeout_sec':45,'env':{'CAPREG_READ_ONLY_CEILING':'1'}}
        self.addCleanup(patch.stopall)
        patch('capreg.codexinstall._lock_path',return_value=self.root/'integration.lock').start()
        patch('capreg.codexinstall.server_entry',return_value=self.entry).start()
        patch('capreg.codexinstall.identity_recipient',return_value='recipient').start()
        patch('capreg.codexinstall._binary',side_effect=lambda name:name).start()
        self.crypto=patch('capreg.codexinstall.subprocess.run',side_effect=self.encryption).start()
    def encryption(self,argv,**kwargs):
        raw=kwargs['input'];result=b'age-encryption.org/v1\n'+raw if '--encrypt'in argv else raw.split(b'\n',1)[1]
        return subprocess.CompletedProcess(argv,0,result,b'')
    def apply(self,**kw):
        args=dict(config=self.config,configs=[self.source],profile='codex-registry',sdk='/sdk',node='/usr/bin/true',python='/usr/bin/true',identity='/key',backup=self.backup,expected=digest(self.original));args.update(kw)
        return install(**args)
    def test_preserves_exact_prefix_and_native_semantics(self):
        out=self.apply();raw=self.config.read_bytes();self.assertTrue(raw.startswith(self.original));new=tomllib.loads(raw.decode());old=tomllib.loads(self.original.decode());new['mcp_servers'].pop('capability_registry');self.assertEqual(new,old);self.assertTrue(out['existingSettingsPreserved']);self.assertEqual(self.config.stat().st_mode&0o777,0o600)
        self.assertEqual((self.backup/'config-before.age').stat().st_mode&0o777,0o600)
    def test_repeat_is_noop_and_rollback_exact_then_reapply(self):
        self.apply();sha=digest(self.config.read_bytes());self.assertFalse(self.apply(expected=sha)['changed']);rollback(self.config,self.backup,'/key');self.assertEqual(self.config.read_bytes(),self.original);self.assertTrue(self.apply(backup=self.root/'second')['changed'])
    def test_baseline_mismatch_has_no_side_effect(self):
        with self.assertRaises(RegistryError):self.apply(expected='0'*64)
        self.assertFalse(self.backup.exists());self.assertEqual(self.config.read_bytes(),self.original)
    def test_namespace_conflict_never_overwrites(self):
        self.config.write_bytes(self.original+b'\n[mcp_servers.capability_registry]\ncommand="different"\n')
        with self.assertRaises(RegistryError):self.apply(expected=digest(self.config.read_bytes()))
    def test_rollback_preserves_later_user_changes(self):
        self.apply();changed=self.config.read_bytes()+b'\n# concurrent user edit\n';self.config.write_bytes(changed)
        with self.assertRaises(RegistryError):rollback(self.config,self.backup,'/key')
        self.assertEqual(self.config.read_bytes(),changed)
    def test_backup_crypto_failure_leaves_native_untouched(self):
        self.crypto.side_effect=lambda *a,**k:subprocess.CompletedProcess([],1,b'',b'no secret diagnostics')
        with self.assertRaises(RegistryError):self.apply()
        self.assertEqual(self.config.read_bytes(),self.original);self.assertFalse(self.backup.exists())
    def test_pre_replace_concurrent_change_refused(self):
        def encrypt(argv,**kw):
            out=self.encryption(argv,**kw)
            if '--decrypt'in argv:self.config.write_bytes(self.original+b'# user changed\n')
            return out
        self.crypto.side_effect=encrypt
        with self.assertRaises(RegistryError):self.apply()
        self.assertTrue(self.config.read_bytes().endswith(b'# user changed\n'));self.assertTrue((self.backup/'receipt.json').exists())
    def test_registry_concurrent_change_refused(self):
        def encrypt(argv,**kw):
            out=self.encryption(argv,**kw)
            if '--decrypt'in argv:self.source.write_text('{}')
            return out
        self.crypto.side_effect=encrypt
        with self.assertRaises(RegistryError):self.apply()
        self.assertEqual(self.config.read_bytes(),self.original)
    def test_recovery_wrong_bytes_refused(self):
        self.apply();(self.backup/'config-before.age').write_bytes(b'age-encryption.org/v1\nmodel="wrong"\n')
        with self.assertRaises(RegistryError):rollback(self.config,self.backup,'/key')
    def test_persistent_profile_rejects_upstreams_and_writes(self):
        # Invoke actual validator instead of setUp's stub.
        from capreg import codexinstall
        actual=server_entry
        d=json.loads(self.source.read_text());d['capabilities']['cli.node']['operations']={'bad':{'args':['change'],'readOnly':False}};self.source.write_text(canonical(d))
        with self.assertRaises(RegistryError):actual([self.source],'codex-registry','/sdk','/usr/bin/true','/usr/bin/true')

    def test_managed_owned_upgrade_preserves_unrelated_bytes_and_encrypted_rollback(self):
        from capreg.codexinstall import toml_value
        old={'command':'/usr/bin/node','args':['/installed/capreg/mcp_server.mjs','/sdk','/python','old','/global.json'],'enabled_tools':['capability_search'],'env':{'CAPREG_READ_ONLY_CEILING':'1'}}
        prefix=self.original+b'\n# preceding user comment\n';suffix=b'\n# retain next section comment\n[unrelated]\ncredential="SYNTHETIC_PRIVATE_MARKER"\n'
        block=b'[mcp_servers.capability_registry]\n'+''.join(k+' = '+toml_value(v)+'\n' for k,v in old.items()).encode()
        original=prefix+block+suffix;self.config.write_bytes(original)
        with self.assertRaises(RegistryError):self.apply(expected=digest(original),state='/local/ledger')
        self.apply(expected=digest(original),state='/local/ledger',replace_owned=True)
        after=self.config.read_bytes();self.assertTrue(after.startswith(prefix));self.assertTrue(after.endswith(suffix))
        rollback(self.config,self.backup,'/key');self.assertEqual(self.config.read_bytes(),original)
    def test_managed_upgrade_rejects_foreign_or_credential_bearing_registry_namespace(self):
        from capreg.codexinstall import owned_entry
        e={'command':'/usr/bin/node','args':['/installed/capreg/mcp_server.mjs','/sdk','/python','old','/global.json'],'enabled_tools':['capability_search'],'env':{'CAPREG_READ_ONLY_CEILING':'1'}}
        self.assertTrue(owned_entry(e))
        self.assertFalse(owned_entry({**e,'env':{**e['env'],'TOKEN':'synthetic'}}))
        self.assertFalse(owned_entry({**e,'args':['/foreign/server.js','/sdk','/python','old','/global.json']}))
    def test_native_replacement_refuses_ambiguous_multiline_headers(self):
        from capreg.codexinstall import replace_entry
        raw=b'note = \"\"\"\n[mcp_servers.capability_registry]\n\"\"\"\n[mcp_servers.capability_registry]\ncommand="old"\n'
        with self.assertRaises(RegistryError):replace_entry(raw,tomllib.loads(raw.decode()),self.entry)

    def test_toml_datetime_preserved(self):
        self.original=b'when = 2026-11-17T03:00:00Z\n'+self.original;self.config.write_bytes(self.original)
        self.assertTrue(self.apply()['changed']);self.assertTrue(self.config.read_bytes().startswith(self.original))
    def test_cooperating_process_rejected_while_lock_held(self):
        from capreg.codexinstall import _native_lock
        ctx=multiprocessing.get_context('fork');ready=ctx.Event();done=ctx.Event()
        def hold():
            with _native_lock(self.config):ready.set();done.wait(10)
        process=ctx.Process(target=hold);process.start();self.assertTrue(ready.wait(5))
        try:
            with self.assertRaises(RegistryError):self.apply()
            self.assertEqual(self.config.read_bytes(),self.original);self.assertFalse(self.backup.exists())
        finally:done.set();process.join(5)
        self.assertEqual(process.exitcode,0);self.assertTrue(self.apply()['changed'])
    def test_runtime_ceiling_refuses_later_declared_write(self):
        from capreg.runtime import call_tool
        from capreg.core import resolve
        d=json.loads(self.source.read_text());d['capabilities']['cli.node']['operations']={'later':{'args':['write'],'readOnly':False}};doc=resolve([d])
        with patch.dict('os.environ',{'CAPREG_READ_ONLY_CEILING':'1'}),patch('capreg.operations.execute_cli',side_effect=AssertionError('must not execute')):
            with self.assertRaises(RegistryError):call_tool(doc,'codex-registry','capability_execute',{'id':'cli.node','operation':'later','inputs':{}})

    def test_relative_native_path_cannot_hide_backup_under_source(self):
        with chdir(self.root):
            with self.assertRaises(RegistryError):self.apply(config=Path('native/config.toml'),backup=self.config.parent/'recovery')
        self.assertEqual(self.config.read_bytes(),self.original);self.assertFalse((self.config.parent/'recovery').exists())
