import unittest
from unittest.mock import patch
from capreg.kib_setup import main


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.plan={'plan':'/fixture/plan.json','sha256':'a'*64,'changes':[{'path':'/fixture/AGENTS.md'}],'blocked':[]}
        self.status={'releaseVerified':True,'legacySkillqConfig':True}
        skill = patch('capreg.kib_setup._chat_skill_plan', return_value={'status': 'installed'})
        skill.start()
        self.addCleanup(skill.stop)

    def test_noninteractive_is_preview_only(self):
        with patch('capreg.kib_setup.kib_install.doctor',return_value=self.status), \
             patch('capreg.kib_setup.kib_migrate.plan',return_value=self.plan), \
             patch('capreg.kib_setup.codex_operator_setup.plan',return_value={'status':'blocked'}), \
             patch('capreg.kib_setup.kib_migrate.apply') as apply, \
             patch('capreg.kib_setup.sys.stdin.isatty',return_value=False):
            self.assertEqual(main([]),0)
            apply.assert_not_called()

    def test_explicit_yes_applies_exact_plan(self):
        with patch('capreg.kib_setup.kib_install.doctor',return_value=self.status), \
             patch('capreg.kib_setup.kib_migrate.plan',return_value=self.plan), \
             patch('capreg.kib_setup.codex_operator_setup.plan',return_value={'status':'blocked'}), \
             patch('capreg.kib_setup.kib_migrate.apply',return_value={'changed':1}) as apply:
            self.assertEqual(main(['--yes']),0)
            apply.assert_called_once_with(self.plan['plan'],self.plan['sha256'])

    def test_fresh_codex_registration_is_previewed_then_applied(self):
        plan = {**self.plan, 'changes': []}
        registration = {'status': 'add'}
        with patch('capreg.kib_setup.kib_install.doctor', return_value=self.status), \
             patch('capreg.kib_setup.kib_migrate.plan', return_value=plan), \
             patch('capreg.kib_setup.kib_migrate.apply') as migrate, \
             patch('capreg.kib_setup.codex_operator_setup.plan', return_value=registration), \
             patch('capreg.kib_setup.codex_operator_setup.apply',
                   return_value={'status': 'registered'}) as add:
            self.assertEqual(main(['--plan-only', '--operator-sdk-root', '/sdk']), 0)
            add.assert_not_called()
            self.assertEqual(main(['--yes', '--operator-sdk-root', '/sdk']), 0)
            add.assert_called_once_with(registration, '/sdk')
            migrate.assert_not_called()
