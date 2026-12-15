"""Skill sync must never write inside sealed macOS application bundles."""
import os
import tempfile
import unittest
from pathlib import Path

import automatic as a
import registration as r
import skillq as q

BUNDLE_SKILL = '/Applications/Hermes Agent.app/Contents/Resources/agent-payload/hermes-agent/.agents/skills'
HOME_SKILL = os.path.expanduser('~/.agents/skills/thing/SKILL.md')


class AppBundleGuardTests(unittest.TestCase):
    def test_in_app_bundle(self):
        self.assertTrue(a.in_app_bundle(BUNDLE_SKILL))
        self.assertFalse(a.in_app_bundle(HOME_SKILL))

    def test_skill_root_rejects_bundle(self):
        self.assertIsNone(a.skill_root(BUNDLE_SKILL))

    def test_project_sources_inside_bundle_are_empty(self):
        self.assertEqual(q.project_sources('/Applications/Hermes Agent.app/Contents/Resources/agent-payload/hermes-agent'), [])

    def test_registration_ignores_bundle_paths(self):
        self.assertTrue(r.ignored(BUNDLE_SKILL))
        self.assertFalse(r.ignored(HOME_SKILL))

    def test_walk_skills_skips_symlink_into_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / 'Fake.app' / 'skills' / 'thing'
            bundle.mkdir(parents=True)
            (bundle / 'SKILL.md').write_text('---\nname: thing\ndescription: d\n---\n')
            shared = root / 'shared'
            shared.mkdir()
            (shared / 'thing').symlink_to(bundle)
            self.assertEqual(list(q.walk_skills(shared)), [])

    def test_policy_updates_never_target_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / 'Fake.app' / 'skills' / 'thing'
            bundle.mkdir(parents=True)
            skill = bundle / 'SKILL.md'
            skill.write_text('---\nname: thing\ndescription: d\n---\n')
            config = {'roots': [], 'plugin_roots': [], 'codex_keep': []}
            self.assertEqual(q.policy_updates([], config, inherited_paths=[skill]), [])
            self.assertFalse((bundle / 'agents').exists())


if __name__ == '__main__':
    unittest.main()
