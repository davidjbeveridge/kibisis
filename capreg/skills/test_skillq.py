import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('skillq', Path(__file__).with_name('skillq.py'))
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


class SkillDirectoryTests(unittest.TestCase):
    def test_yaml_variants_and_unterminated_frontmatter(self):
        self.assertEqual(q.metadata('---\nname: "my-skill"\ndescription: >-\n  Read reports:\n  extract tables.\n---\nBody'), {'name':'my-skill','description':'Read reports: extract tables.'})
        self.assertEqual(q.metadata("---\nname: my-skill\ndescription: 'It''s useful: yes'\n---\nBody")['description'], "It's useful: yes")
        self.assertEqual(q.metadata('---\nname: my-skill\ndescription: "multi\n  line text"\n---\nBody')['description'], 'multi line text')
        with self.assertRaises(ValueError):
            q.metadata('---\nname: bad')

    def test_walk_preserves_links_avoids_cycles_and_skill_assets(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            root = Path(temp)
            skill = root / 'real'
            skill.mkdir()
            (skill / 'SKILL.md').write_text('hello')
            (skill / 'assets').mkdir()
            (skill / 'assets/SKILL.md').write_text('do not index')
            (root / '.backup').mkdir()
            (root / '.backup/SKILL.md').write_text('do not index')
            (root / 'linked').symlink_to(skill, target_is_directory=True)
            (root / 'cycle').symlink_to(root, target_is_directory=True)
            found = list(q.walk_skills(root))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].resolve(), (skill / 'SKILL.md').resolve())

    def test_exact_query_deduplication_and_ambiguity(self):
        entries = [dict(id='agents/cloudflare',name='cloudflare',description='Build Cloudflare Workers',path='/agents/cloudflare/SKILL.md',sha256='a'), dict(id='codex/cloudflare',name='cloudflare',description='Build Cloudflare Workers',path='/codex/cloudflare/SKILL.md',sha256='a'),dict(id='other/cloudflare',name='cloudflare',description='Another cloud workflow',path='/other/cloudflare/SKILL.md',sha256='b')]
        result = q.ranked(entries, 'cloudflare')
        self.assertEqual(len(result), 2)
        self.assertEqual(len(result[0]['copies']), 1)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            q.select(entries, 'cloudflare')
        self.assertEqual(q.select(entries, 'other/cloudflare')['sha256'], 'b')
        self.assertEqual(q.ranked(entries, 'nonexistent'), [])

    def test_catalog_excludes_previously_disabled_skills(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            root = Path(temp)
            for name in ['on', 'off']:
                d = root / name
                d.mkdir()
                (d/'SKILL.md').write_text(f'---\nname: {name}\ndescription: test\n---\n')
            entries, errors = q.catalog({'roots':[{'name':'test','path':str(root)}], 'exclude':[str(root/'off/SKILL.md')]},cwd=root)
            self.assertEqual([e['name'] for e in entries], ['on'])
            self.assertEqual(errors, [])

    def test_installed_plugin_versions_exclude_stale_and_disabled_packages(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home = Path(temp)
            cache = home / '.codex/plugins/cache/market/active'
            for version in ['1.0.0', '9.0.0']:
                (cache/version/'skills').mkdir(parents=True)
            local=home/'working-plugin/skills';local.mkdir(parents=True)
            local_cache=home/'.codex/plugins/cache/market/local/1.0.0/skills';local_cache.mkdir(parents=True)
            snapshot = {'marketplaces':[{'name':'market','plugins':[
                {'name':'active','version':'1.0.0','installed':True,'enabled':True},
                {'name':'disabled','version':'1.0.0','installed':True,'enabled':False},
                {'name':'uninstalled','version':'1.0.0','installed':False,'enabled':True},
                {'name':'local','version':'1.0.0','installed':True,'enabled':True,'source':{'type':'local','path':str(local.parent)}},
            ]}], 'marketplaceLoadErrors':[]}
            executable = home/'bin/codex'
            executable.parent.mkdir()
            executable.write_text('#!/usr/bin/env python3\nimport sys,json\nfor line in sys.stdin:\n request=json.loads(line)\n if "id" in request:\n  result='+repr(snapshot)+' if request["method"]=="plugin/installed" else {}\n  print(json.dumps({"id":request["id"],"result":result}),flush=True)\n')
            executable.chmod(0o755)
            with patch.object(q,'HOME',home), patch.dict(os.environ, {'PATH':str(executable.parent)+os.pathsep+os.environ['PATH']}):
                roots = q.installed_plugins(str(executable))
            self.assertEqual(roots,[{'name':'plugin/market/active','path':str(cache/'1.0.0/skills')},{'name':'plugin/market/local','path':str(local),'policy_paths':[str(local_cache)]}])

    def test_active_cache_policy_is_repaired_without_duplicate_index_entries(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);live=home/'live/skills';cache=home/'cache/1/skills';stale=home/'cache/0/skills'
            for root in [live,cache,stale]:
                skill=root/'example';skill.mkdir(parents=True)
                (skill/'SKILL.md').write_text('---\nname: example\ndescription: Active plugin fixture\n---\nInstructions.\n')
            config={'roots':[],'plugin_roots':[{'name':'plugin/market/example','path':str(live),'policy_paths':[str(cache)]}]}
            with patch.object(q,'HOME',home):
                entries,errors=q.catalog(config,cwd=home)
                updates=q.policy_updates(entries,config);q.write_policies(updates)
            self.assertEqual(len(entries),1);self.assertFalse(errors)
            for root in [live,cache]:self.assertIn('allow_implicit_invocation: false',(root/'example/agents/openai.yaml').read_text())
            self.assertFalse((stale/'example/agents/openai.yaml').exists())

    def test_nested_same_basename_skills_have_distinct_ids(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            root=Path(temp)
            for prefix in ['one','two']:
                path=root/prefix/'same'
                path.mkdir(parents=True)
                (path/'SKILL.md').write_text(f'---\nname: same\ndescription: {prefix}\n---\n')
            entries, _ = q.catalog({'roots':[{'name':'test','path':str(root)}]},cwd=root)
            self.assertEqual([e['id'] for e in entries],['test/one/same','test/two/same'])
            self.assertEqual(q.select(entries,'test/two/same')['description'],'two')

    def test_sync_is_idempotent_preserves_unrelated_configuration(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home = Path(temp)
            target = home/'.codex/config.toml'
            target.parent.mkdir()
            original = '# user comment\nmodel = "selected-model"\n[skills]\nmax_context_tokens = 512\n[[skills.config]]\npath = "/old/SKILL.md"\nenabled = false\n'
            target.write_text(original)
            entries = [dict(name='special',path='/new/SKILL.md',source='agents'),dict(name='skill-search',path='/search/SKILL.md',source='agents')]
            with patch.object(q,'HOME',home):
                self.assertTrue(q.sync_codex(entries, {})['changed'])
                first = target.read_text()
                self.assertTrue(first.startswith(original.rstrip()))
                self.assertFalse(q.sync_codex(entries, {})['changed'])
                self.assertEqual(first, target.read_text())
                self.assertNotIn('/search/', first)

    def test_explicit_policy_preserves_interface_dependencies_and_other_policy(self):
        original = ('interface:\n  display_name: "Keep me"\n'
                    'policy: # operator policy\n  # keep this comment\n'
                    '  allow_implicit_invocation: true # existing choice\n  other_setting: "keep"\n'
                    'dependencies:\n  tools: []\n')
        changed = q.explicit_only_yaml(original)
        self.assertEqual(changed, original.replace('invocation: true', 'invocation: false'))
        self.assertEqual(q.explicit_only_yaml(changed), changed)
        with self.assertRaises(ValueError):
            q.explicit_only_yaml('policy: {allow_implicit_invocation: true}\n')
        self.assertIn('allow_implicit_invocation: false', q.explicit_only_yaml('interface:\n  display_name: "Keep"\n'))

    def test_sync_migrates_disables_to_explicit_policy_and_preserves_operator_settings(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home = Path(temp)
            target = home/'.codex/config.toml'
            target.parent.mkdir()
            old = home/'plugins/old/documents/SKILL.md'
            new = home/'plugins/new/documents/SKILL.md'
            for path in [old, new]:
                path.parent.mkdir(parents=True)
                path.write_text('---\nname: documents\ndescription: A document skill\n---\nDo the task.\n')
            disabled = home/'operator-disabled/SKILL.md'
            disabled.parent.mkdir()
            disabled.write_text('---\nname: disabled\ndescription: Disabled by operator\n---\n')
            original = ('model = "selected-model"\n[[skills.config]]\npath = '+json.dumps(str(disabled))+'\nenabled = false\n')
            target.write_text(original+'\n# BEGIN skill-directory managed overrides\n[[skills.config]]\npath = '+json.dumps(str(old))+'\nenabled = false\n# END skill-directory managed overrides\n')
            entries = [dict(name='documents',path=str(new),source='plugin/runtime/documents'),dict(name='disabled',path=str(disabled),source='codex')]
            with patch.object(q, 'HOME', home):
                result = q.sync_codex(entries, {})
                self.assertEqual(result['policy_updates'], 2)
                parsed=q.tomllib.loads(target.read_text())
                self.assertEqual(parsed['skills']['config'],[{'path':str(disabled),'enabled':False}])
                for path in [old,new]:
                    policy=path.parent/'agents/openai.yaml'
                    self.assertIn('allow_implicit_invocation: false',policy.read_text())
                    self.assertTrue(path.read_text().endswith('Do the task.\n'))
                self.assertFalse((disabled.parent/'agents/openai.yaml').exists())
                self.assertFalse(q.sync_codex(entries,{})['changed'])
                manifest=json.loads((home/'.local/state/skill-directory/installation.json').read_text())
                self.assertEqual(len(manifest['changes']),2)


if __name__ == '__main__':
    unittest.main()
