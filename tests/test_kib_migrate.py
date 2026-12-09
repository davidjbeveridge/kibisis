import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg import kib_migrate as migration


class KibMigrationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        env=patch.dict(os.environ,{'HOME':str(self.home)})
        env.start();self.addCleanup(env.stop)
        installed=patch('capreg.kib_migrate._require_install')
        installed.start();self.addCleanup(installed.stop)
        self.launcher=self.home/'.local/bin/kib'
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text('fixture')
        self.agents=self.home/'.codex/AGENTS.md'
        self.agents.parent.mkdir()
        self.original='User text stays.\n## Selective skill discovery\n\nBefore specialized work use ~/.local/bin/skillq search.\nUse \x60skillq install\x60 and \x60capreg list\x60.\n'
        self.agents.write_text(self.original)

    def test_plan_apply_rollback_preserve_legacy_data(self):
        config=self.home/'.config/skill-directory/config.json'
        config.parent.mkdir(parents=True)
        config.write_text('{"roots":[],"exclude":[]}')
        before=config.read_bytes()
        plan=migration.plan()
        self.assertEqual(len(plan['changes']),1)
        self.assertEqual(self.agents.read_text(),self.original)
        result=migration.apply(plan['plan'],plan['sha256'])
        self.assertIn('~/.local/bin/kib search',self.agents.read_text())
        self.assertIn('\x60kib registry list\x60',self.agents.read_text())
        self.assertEqual(config.read_bytes(),before)
        self.assertEqual(migration.rollback(result['receipt'],result['receiptSha256'])['restored'],1)
        self.assertEqual(self.agents.read_text(),self.original)

    def test_drift_and_foreign_instruction_preserved(self):
        unowned=self.home/'.claude/CLAUDE.md'
        unowned.parent.mkdir()
        unowned.write_text('My instructions say \x60skillq search\x60.')
        plan=migration.plan()
        self.agents.write_text(self.original+'New edit')
        with self.assertRaises(RegistryError):
            migration.apply(plan['plan'],plan['sha256'])
        self.assertIn('skillq search',unowned.read_text())

    def test_native_surgical_json_and_toml(self):
        old={'command':'/usr/bin/node','args':['/old/capreg/mcp_server.mjs','/sdk','/python','profile','/registry.json'],
             'env':{'PRIVATE':'preserve'}}
        new={'command':str(self.launcher),'args':['mcp-bridge','--profile','profile']}
        raw='{"mcpServers":{"other":{"command":"unrelated"}, /* keep comment */ "capability_registry":'+json.dumps(old)+'},"other":"unchanged"}'
        with patch('capreg.kib_migrate._bridge',return_value=new):
            after=migration._edit(raw,migration._native(raw,'claude'))
            self.assertIn('/* keep comment */',after)
            self.assertIn('"PRIVATE": "preserve"',after)
            toml='model = "keep"\n[mcp_servers.capability_registry]\ncommand = "/usr/bin/node" # keep this\nargs = '+json.dumps(old['args'])+'\n[mcp_servers.capability_registry.env]\nPRIVATE = "preserve"\n'
            after=migration._edit(toml,migration._native(toml,'codex'))
            self.assertIn('# keep this',after)
            self.assertIn('PRIVATE = "preserve"',after)
            self.assertIn('model = "keep"',after)

    def test_rollback_refuses_later_edit(self):
        plan=migration.plan()
        result=migration.apply(plan['plan'],plan['sha256'])
        self.agents.write_text(self.agents.read_text()+'User edit.')
        with self.assertRaises(RegistryError):
            migration.rollback(result['receipt'],result['receiptSha256'])
        self.assertTrue(self.agents.read_text().endswith('User edit.'))
