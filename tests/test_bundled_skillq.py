"""Isolated tests of the consolidated in-process Skillq adapter."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.bundled_skillq import bundled_contract, BundledSkillqAdapter
from capreg.core import RegistryError
from capreg.skillq import SkillqAdapter


class BundledSkillqTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.global_root = self.root / 'library'
        self.global_root.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / '.git').mkdir()
        self.sibling = self.root / 'sibling'
        self.sibling.mkdir()
        (self.sibling / '.git').mkdir()
        self.public = self.make_skill(self.global_root, 'pdf', 'Extract PDF tables')
        self.excluded = self.make_skill(self.global_root, 'disabled', 'Extract PDF')
        self.project_skill = self.make_skill(self.project / '.agents/skills', 'deploy', 'Deploy a worker')
        self.make_skill(self.sibling / '.agents/skills', 'secret', 'Sibling-only skill')
        self.config = self.root / 'skillq-config.json'
        self.config.write_text(json.dumps({'roots': [{'name': 'agents', 'path': str(self.global_root)}],
                                           'exclude': [str(self.excluded)], 'plugin_roots': []}))
        self.contract = bundled_contract(str(self.config), str(self.project))
        self.contract_file = self.root / 'contract.json'
        self.contract_file.write_text(json.dumps(self.contract))

    def make_skill(self, root, name, description):
        path = root / name / 'SKILL.md'
        path.parent.mkdir(parents=True)
        path.write_text(f'---\nname: {name}\ndescription: {description}\n---\nInstructions for {name}.\n')
        return path

    def test_shared_adapter_preserves_ranked_discovery_and_scope(self):
        adapter = SkillqAdapter.load(self.contract_file)
        self.assertIsInstance(adapter, BundledSkillqAdapter)
        metadata = adapter.metadata()
        locators = {x['locator'] for x in metadata['capabilities'].values()}
        self.assertIn('skillq:agents/pdf', locators)
        self.assertEqual(len(locators), 2)
        self.assertFalse(any('disabled' in x or 'secret' in x for x in locators))
        result = adapter.search('PDF tables')['capabilities']
        self.assertEqual([x['locator'] for x in result.values()], ['skillq:agents/pdf'])
        read = adapter.read('agents/pdf')
        self.assertEqual(read['body'], self.public.read_text())
        self.assertEqual(read['sha256'], hashlib.sha256(self.public.read_text().encode()).hexdigest())
        self.assertFalse(read['cached'])
        self.assertFalse((self.public.parent / 'agents').exists())

    def test_read_refuses_unqualified_out_of_scope_and_path_traversal(self):
        adapter = SkillqAdapter.load(self.contract_file)
        for value in ('pdf', 'agents/disabled', 'agents/../pdf', '/etc/passwd'):
            with self.subTest(value=value), self.assertRaises(RegistryError):
                adapter.read(value)

    def test_pin_and_malformed_config_fail_closed(self):
        with self.assertRaises(RegistryError):
            BundledSkillqAdapter({**self.contract, 'sha256': '0' * 64})
        adapter = BundledSkillqAdapter(self.contract)
        with patch('capreg.bundled_skillq._source_hash', return_value='0' * 64):
            with self.assertRaises(RegistryError):
                adapter.metadata()
        self.config.write_text('{}')
        with self.assertRaises(RegistryError):
            adapter.metadata()

    def test_config_edits_visible_and_malformed_skills_fail_closed(self):
        adapter = BundledSkillqAdapter(self.contract)
        self.public.write_text(self.public.read_text().replace('Extract PDF tables', 'Render Markdown'))
        self.assertFalse(adapter.search('tables')['capabilities'])
        self.assertTrue(adapter.search('Markdown')['capabilities'])
        self.public.write_text('bad skill')
        with self.assertRaises(RegistryError):
            adapter.metadata()


if __name__ == '__main__':
    unittest.main()
