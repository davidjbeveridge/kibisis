import copy
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError, canonical, resolve
from capreg.managed import (approve, approved_entries, fingerprint, initialize,
                            machine_state, prepare, readiness, reconcile, report, revoke,rollback)
from capreg.operations import digest
from capreg.runtime import call_tool


class Managed(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve(); self.state = self.root / 'machine.json'
        self.skill = self.root / 'SKILL.md'; self.skill.write_text('# Receipt\nApproved shared instruction.\n')
        self.entry = {'kind':'skill','title':'Shared','portability':'portable',
                      'provenance':{'source':'unit-test','method':'local-review'},
                      'locator':'file:' + str(self.skill)}
        self.doc = resolve([{'schemaVersion':1,'layer':'global','capabilities':{'skill.shared':self.entry},
                             'profiles':{'automatic':{'harness':'codex','expose':[],'approvedInstalled':True}}}])
        initialize(self.state)
        self.env = patch.dict(os.environ, {'CAPREG_MACHINE_STATE':str(self.state)})
        self.env.start(); self.addCleanup(self.env.stop)

    def adopt(self, ident='skill.shared', clients=('codex',)):
        return approve(self.doc, self.state, ident, clients, 'David', fingerprint(self.doc['capabilities'][ident]))

    def test_new_approval_is_picked_up_without_profile_edit(self):
        self.assertEqual(call_tool(self.doc,'automatic','capability_search',{})['capabilities'], [])
        self.adopt()
        self.assertEqual(call_tool(self.doc,'automatic','skill_read',{'id':'skill.shared'})['body'], self.skill.read_text())
        self.assertEqual(self.doc['profiles']['automatic']['expose'], [])

    def test_upgrade_revoke_disable_and_client_scope_fail_closed(self):
        self.adopt()
        self.assertFalse(approved_entries(self.doc,self.state,'opencode'))
        self.skill.write_text('Changed executable instructions')
        self.assertFalse(approved_entries(self.doc,self.state,'codex'))
        self.adopt(); revoke(self.state,'skill.shared')
        self.assertFalse(approved_entries(self.doc,self.state,'codex'))
        self.adopt(); self.doc['capabilities']['skill.shared']['enabled'] = False
        self.assertFalse(approved_entries(self.doc,self.state,'codex'))

    def test_sync_metadata_cannot_grant_or_reuse_approval(self):
        self.adopt(); self.doc['capabilities']['skill.evil'] = copy.deepcopy(self.entry)
        self.assertNotIn('skill.evil',approved_entries(self.doc,self.state,'codex'))
        self.doc['capabilities']['skill.shared']['title'] = 'Changed metadata'
        self.assertFalse(approved_entries(self.doc,self.state,'codex'))
        self.assertIn('re-review',report(self.doc,self.state,'codex')['entries'][1]['reason'])

    def test_foreign_ledger_and_symlink_rejected(self):
        state = machine_state(self.state); state['machine'] = 'another-machine'
        self.state.write_text(canonical(state))
        with self.assertRaises(RegistryError): machine_state(self.state)
        link = self.root / 'alias'; link.symlink_to(self.state)
        with self.assertRaises(RegistryError): initialize(link)

    def test_receipts_never_belong_in_git(self):
        (self.root / '.git').mkdir()
        with self.assertRaises(RegistryError): initialize(self.root / 'nested/machine.json')

    def test_explicit_review_fingerprint_and_omissions(self):
        with self.assertRaises(RegistryError): approve(self.doc,self.state,'skill.shared',['codex'],'David','0'*64)
        self.doc['capabilities']['skill.shared']['omissions'] = [{'field':'locator','action':'review'}]
        with self.assertRaises(RegistryError): self.adopt()

    def test_endpoint_or_oauth_identity_change_invalidates_binding(self):
        entry = {'kind':'connector','title':'Hosted','portability':'portable',
                 'provenance':self.entry['provenance'],'url':'https://example.com/mcp',
                 'tools':['read_status'],'readOnly':True,'upstreamIdentity':'account-reviewed',
                 'secretRefs':{'bearer':'env:CAPREG_TEST_AUTH'}}
        self.doc['capabilities']['connector.hosted'] = entry
        with patch.dict(os.environ, {'CAPREG_TEST_AUTH':'sentinel-private-value'}):
            self.adopt('connector.hosted')
            self.assertIn('connector.hosted',approved_entries(self.doc,self.state,'codex'))
            for field,value in [('url','https://changed.example/mcp'),('upstreamIdentity','other-account')]:
                changed = dict(entry); changed[field] = value
                self.assertIsNotNone(readiness(changed,machine_state(self.state)['approvals']['connector.hosted'],'codex'))
        self.assertNotIn('sentinel-private-value',self.state.read_text())
        self.assertNotIn('sentinel-private-value',canonical(report(self.doc,self.state,'codex')))

    def test_no_secret_value_in_upstream_subprocess_payload(self):
        from capreg.operations import upstream
        entry = {'kind':'connector','title':'Hosted','portability':'portable',
                 'provenance':self.entry['provenance'],'url':'https://example.com/mcp',
                 'tools':['read_status'],'readOnly':True,'upstreamIdentity':'account-reviewed',
                 'secretRefs':{'bearer':'env:CAPREG_TEST_AUTH'}}
        self.doc['capabilities']['connector.hosted'] = entry
        with patch.dict(os.environ, {'CAPREG_TEST_AUTH':'sentinel-private-value'}):
            self.adopt('connector.hosted')
            import subprocess
            with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"ok":true}','')) as run:
                upstream(entry,'/sdk','call','read_status',{},client='codex')
            payload = run.call_args.kwargs['input']
            self.assertNotIn('sentinel-private-value',payload)
            self.assertEqual(json.loads(payload)['connection']['bearerEnv'],'CAPREG_TEST_AUTH')

    def test_read_only_annotation_cannot_be_expanded_during_running_session(self):
        entry = {'kind':'cli','title':'Python','portability':'portable','provenance':self.entry['provenance'],
                 'locator':sys.executable,'operations':{'write':{'args':['--version'],'readOnly':False}}}
        self.doc['capabilities']['cli.python'] = entry; self.adopt('cli.python')
        with self.assertRaises(RegistryError): call_tool(self.doc,'automatic','capability_execute',{'id':'cli.python','operation':'write','inputs':{}})

    def test_vendor_extensions_do_not_cross_harnesses(self):
        entry = {'kind':'mod','title':'Claude mod','portability':'native-only','nativeHarness':'claude',
                 'extensionApi':'claude-mod','provenance':self.entry['provenance'],'locator':str(self.skill)}
        self.doc['capabilities']['mod.claude'] = entry
        with self.assertRaises(RegistryError): self.adopt('mod.claude')
        self.assertIn('vendor-bound',readiness(entry,None,'opencode'))

    def test_machine_rollback_preserves_concurrent_changes(self):
        result=self.adopt();backup=result['backup']
        with self.assertRaises(RegistryError):rollback(self.state,backup,'0'*64)
        self.assertIn('skill.shared',machine_state(self.state)['approvals'])
        rollback(self.state,backup,digest(self.state))
        self.assertEqual(machine_state(self.state)['approvals'],{})

    def test_automatic_runtime_cannot_install_from_synced_metadata(self):
        entry={'kind':'mcp','title':'Unpinned','portability':'portable','provenance':self.entry['provenance'],
               'command':'/usr/bin/npx','args':['-y','unreviewed-latest'],'tools':['read_status']}
        self.doc['capabilities']['mcp.unpinned']=entry
        with self.assertRaises(RegistryError):self.adopt('mcp.unpinned')

    def test_existing_review_ownership_cannot_be_silently_replaced(self):
        self.adopt()
        with self.assertRaises(RegistryError):approve(self.doc,self.state,'skill.shared',['codex'],'Other owner',fingerprint(self.entry))

    def test_reconcile_preserves_ownership_and_does_not_auto_expose(self):
        target = self.root/'global.json'; target.write_text(canonical(self.doc))
        candidate = self.root/'candidate.json'
        entry = dict(self.entry); entry['title'] = 'Another shared skill'
        candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'skill.new':entry}}))
        result = reconcile([target],target,candidate,'skill.new','David',fingerprint(entry))
        self.assertFalse(result['machineApproved']); self.assertFalse(result['exposureChanged'])
        self.assertTrue(Path(result['backup']).is_file())
        self.assertEqual(json.loads(target.read_text())['profiles'],self.doc['profiles'])
        self.assertEqual(json.loads(target.read_text())['capabilities']['skill.new']['owner'],'David')
        self.assertNotIn('skill.new',machine_state(self.state)['approvals'])
        candidate.write_text(canonical({'schemaVersion':1,'layer':'global','capabilities':{'skill.shared':entry}}))
        with self.assertRaises(RegistryError): reconcile([target],target,candidate,'skill.shared','David',fingerprint(entry))


if __name__ == '__main__': unittest.main()
