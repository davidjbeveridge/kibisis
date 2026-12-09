"""Exercise actual installation/rollback in an isolated home, without model calls."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class InstallationTests(unittest.TestCase):
    def test_install_sync_conflict_and_rollback(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temporary:
            home = Path(temporary)
            codex = home/'.codex'
            codex.mkdir()
            config = '# preserved comment\nmodel = "user-selected-model"\n[features]\nmulti_agent = false\n'
            agents = 'Preserve these user instructions.\n'
            (codex/'config.toml').write_text(config)
            (codex/'AGENTS.md').write_text(agents)
            skill = codex/'skills/example'
            skill.mkdir(parents=True)
            body = '---\nname: example\ndescription: Test the distinctive sample workflow\n---\nOriginal instructions.\n'
            (skill/'SKILL.md').write_text(body)
            (skill/'agents').mkdir()
            original_metadata = 'interface:\n  display_name: "Example"\n'
            (skill/'agents/openai.yaml').write_text(original_metadata)
            env = dict(os.environ, HOME=str(home), CODEX_HOME=str(codex))
            env.pop('SKILLQ_CONFIG', None)
            def run(*args):
                result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=45)
                return result
            result = run('python3', str(HERE/'install.py'), '--base-only')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((skill/'SKILL.md').read_text(),body)
            self.assertIn('allow_implicit_invocation: false',(skill/'agents/openai.yaml').read_text())
            native = json.loads((home/'.config/skill-directory/config.json').read_text())['codex_command']
            rendered = run(native,'debug','prompt-input','Inspect available skills')
            self.assertEqual(rendered.returncode,0,rendered.stderr)
            self.assertNotIn('- example:',rendered.stdout)
            result = run(str(home/'.local/bin/skillq'), 'search', 'distinctive sample', '--json')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)[0]['name'],'example')
            result = run(str(home/'.local/bin/skillq'), 'read', 'example')
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertTrue(result.stdout.endswith(body))
            result = run(str(home/'.local/bin/skillq'), 'sync-codex')
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertFalse(json.loads(result.stdout)['changed'])
            # Later user edits must block rollback without touching any files.
            path = codex/'AGENTS.md'
            installed = path.read_text()
            path.write_text(installed+'Later user edit.\n')
            undo = home/'.local/share/skill-directory/install.py'
            result = run('python3',str(undo),'--rollback')
            self.assertNotEqual(result.returncode,0)
            self.assertIn('files changed since installation',result.stderr)
            self.assertTrue((home/'.local/bin/skillq').exists())
            self.assertTrue(path.read_text().endswith('Later user edit.\n'))
            path.write_text(installed)
            result = run('python3',str(undo),'--rollback')
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(path.read_text(),agents)
            self.assertEqual((skill/'agents/openai.yaml').read_text(),original_metadata)
            self.assertEqual((codex/'config.toml').read_text(),config)
            self.assertEqual((skill/'SKILL.md').read_text(),body)
            self.assertFalse((home/'.local/bin/skillq').exists())
            self.assertFalse((home/'.agents/skills/skill-search/SKILL.md').exists())


if __name__ == '__main__':
    unittest.main()
