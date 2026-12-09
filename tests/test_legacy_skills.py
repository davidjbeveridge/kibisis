import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.legacy_skills import plan_legacy, adopt_legacy
from capreg.skills import skillq as engine


class LegacySkillsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        patcher = patch.object(engine, 'HOME', self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def skill(self, root, name, body='Instructions'):
        file = self.home / root / name / 'SKILL.md'
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f'---\nname: {name}\ndescription: Legacy workflow\n---\n{body}\n')
        return file

    def test_adopt_installed_without_copying_or_enabling(self):
        first = self.skill('.agents/skills', 'shared')
        self.skill('.claude/skills', 'shared', 'Different instructions')
        disabled = self.skill('.codex/skills', 'disabled')
        (self.home / '.codex/config.toml').write_text(
            '[[skills.config]]\npath = ' + json.dumps(str(disabled)) + '\nenabled = false\n')
        (self.home / '.agents/skills/broken').symlink_to(self.home / 'missing')
        self.skill('project/.agents/skills', 'project')
        plan = self.home / 'plan.json'
        result = plan_legacy(plan)
        self.assertEqual(result['skills'], 2)
        self.assertEqual(result['sameNameVariants'], 1)
        self.assertEqual(result['brokenLinks'], 1)
        config = self.home / 'adopted.json'
        old = first.read_bytes()
        adopt_legacy(plan, result['sha256'], config)
        entries, errors = engine.catalog(json.loads(config.read_text()), cwd=self.home)
        self.assertEqual({row['id'] for row in entries}, {'agents/shared', 'claude/shared'})
        self.assertEqual(first.read_bytes(), old)
        self.assertFalse((first.parent / 'agents').exists())
        self.assertFalse(errors)
        with self.assertRaises(FileExistsError):
            adopt_legacy(plan, result['sha256'], config)

    def test_existing_config_preserved_and_review_invalidated_on_drift(self):
        file = self.skill('.agents/skills', 'current')
        self.skill('.claude/skills', 'other')
        legacy = self.home / '.config/skill-directory/config.json'
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({'roots': [{'name':'agents', 'path': str(file.parent.parent)}],
            'plugin_roots': [], 'exclude': [], 'shared_library': True, 'codex_keep': ['current']}))
        original = legacy.read_bytes()
        plan = self.home / 'plan.json'
        result = plan_legacy(plan)
        self.assertEqual(result['skills'], 1)
        self.assertEqual(result['otherNativeRoots'], 1)
        output = self.home / 'adopted.json'
        adopt_legacy(plan, result['sha256'], output)
        self.assertEqual(json.loads(output.read_text()), json.loads(original))
        self.assertEqual(legacy.read_bytes(), original)
        file.write_text(file.read_text() + 'changed')
        with self.assertRaises(RegistryError):
            adopt_legacy(plan, result['sha256'], self.home / 'stale.json')
        self.assertFalse((self.home / 'stale.json').exists())

    def test_project_scope_not_added_to_global_roots(self):
        self.skill('.agents/skills', 'global')
        self.skill('one/.agents/skills', 'local')
        self.skill('two/.agents/skills', 'unrelated')
        (self.home / 'one/.git').mkdir()
        plan = self.home / 'plan.json'
        result = plan_legacy(plan, project=self.home / 'one')
        self.assertEqual(result['skills'], 2)
        doc = json.loads(plan.read_text())
        self.assertFalse(any('/one/' in r['path'] for r in doc['configuration']['roots']))
        self.assertFalse(any('unrelated' in e['id'] for e in doc['skills']))
