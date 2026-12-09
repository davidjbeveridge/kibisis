import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import automatic as a
import registration as r
q=a.q

class RegistrationTests(unittest.TestCase):
    def setup(self,root):
        home=root/'home';home.mkdir();config=home/'.config/skill-directory/config.json';config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'roots':[{'name':'agents','path':str(home/'.agents/skills')}],'plugin_roots':[],'codex_keep':['imagegen']}))
        return home,config
    def skill(self,path,name='custom'):
        path.mkdir(parents=True);(path/'SKILL.md').write_text(f'---\nname: {name}\ndescription: Custom automatic registration fixture\n---\nOriginal body.\n');return path/'SKILL.md'
    def sync(self,home,config,path):
        with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):return a.auto_sync(home,[str(path)])
    def records(self,home):return json.loads((home/'.local/state/skill-directory/registrations.json').read_text())
    def test_custom_global_alias_search_policy_and_idempotence(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);skill=self.skill(root/'arbitrary destination/custom')
            original=skill.read_bytes();result=self.sync(home,config,skill)
            self.assertEqual(result['registrations_created'],1)
            record=self.records(home)[str(skill.parent.resolve())];alias=Path(record['alias'])
            self.assertIsNone(record['project']);self.assertEqual(alias.resolve(),skill.parent.resolve())
            self.assertIn('allow_implicit_invocation: false',(alias/'agents/openai.yaml').read_text())
            self.assertEqual(skill.read_bytes(),original)
            self.assertEqual(self.sync(home,config,skill)['registrations_created'],0)
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                entries,errors=q.catalog(cwd=home)
            self.assertEqual([e['name'] for e in entries],['custom']);self.assertEqual(errors,[])
    def test_external_project_custom_alias_stays_scoped(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);project=root/'external project';(project/'.git').mkdir(parents=True)
            skill=self.skill(project/'custom destination/custom');self.sync(home,config,skill)
            record=self.records(home)[str(skill.parent.resolve())]
            self.assertEqual(record['project'],str(project));self.assertTrue(Path(record['alias']).is_relative_to(project))
            sibling=root/'sibling';(sibling/'.git').mkdir(parents=True)
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                self.assertEqual([e['name'] for e in q.catalog(cwd=project)[0]],['custom'])
                self.assertEqual(q.catalog(cwd=sibling)[0],[])
    def test_policy_and_recovery_receipts_precede_picker_visibility(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);skill=self.skill(root/'custom');symlink=Path.symlink_to
            def publish(alias,target,**kwargs):
                self.assertIn('allow_implicit_invocation: false',(Path(target)/'agents/openai.yaml').read_text())
                ledger=json.loads((home/'.local/state/skill-directory/installation.json').read_text())
                self.assertTrue(any(c['path']==str(skill.parent/'agents/openai.yaml') for c in ledger['changes']))
                return symlink(alias,target,**kwargs)
            with patch.object(Path,'symlink_to',publish):self.sync(home,config,skill)
            ledger=json.loads((home/'.local/state/skill-directory/installation.json').read_text())
            self.assertEqual(len(ledger['changes']),2)
    def test_native_external_project_needs_no_alias(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);project=root/'external';skill=self.skill(project/'.agents/skills/custom')
            result=self.sync(home,config,skill)
            self.assertEqual(result['registrations_created'],0)
            self.assertIn('allow_implicit_invocation: false',(skill.parent/'agents/openai.yaml').read_text())
    def test_custom_skill_inside_codex_worktree_stays_scoped(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);project=home/'.codex/worktrees/project'
            (project/'.git').mkdir(parents=True)
            skill=self.skill(project/'custom/skilled')
            self.sync(home,config,skill)
            record=self.records(home)[str(skill.parent.resolve())]
            self.assertEqual(record['project'],str(project))
    def test_global_other_harness_and_book_project_scopes(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root)
            pi=home/'.pi/agent';pi.mkdir(parents=True);(pi/'AGENTS.md').write_text('Global Pi instructions')
            global_skill=self.skill(pi/'skills/global')
            book=root/'book';book.mkdir();(book/'world-bible.md').write_text('Project canon')
            book_skill=self.skill(book/'skills/local')
            self.sync(home,config,global_skill);self.sync(home,config,book_skill)
            records=self.records(home)
            self.assertIsNone(records[str(global_skill.parent.resolve())]['project'])
            self.assertEqual(records[str(book_skill.parent.resolve())]['project'],str(book))
    def test_cached_staging_and_invalid_files_are_not_registered(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root)
            for directory in [root/'node_modules/pkg/example',root/'.npm/cache/example',root/'skill-install-abc/repo/example']:
                self.assertEqual(self.sync(home,config,self.skill(directory))['registrations_created'],0)
                self.assertFalse((directory/'agents/openai.yaml').exists())
            bad=root/'bad';bad.mkdir();(bad/'SKILL.md').write_text('A README without skill metadata')
            self.assertEqual(self.sync(home,config,bad/'SKILL.md')['registrations_created'],0)
    def test_existing_alias_collision_is_preserved(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);skill=self.skill(root/'custom')
            tag=q.hashlib.sha256(str(skill.parent.resolve()).encode()).hexdigest()[:16]
            alias=home/f'.agents/skills/skillq-custom-{tag}';alias.mkdir(parents=True);(alias/'operator.txt').write_text('Keep')
            result=self.sync(home,config,skill)
            self.assertEqual(result['registration_conflicts'],1);self.assertEqual((alias/'operator.txt').read_text(),'Keep')
    def test_custom_skill_named_like_core_is_explicit_only(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);skill=self.skill(root/'custom','imagegen');self.sync(home,config,skill)
            self.assertIn('allow_implicit_invocation: false',(skill.parent/'agents/openai.yaml').read_text())
    def test_operator_disable_is_not_reintroduced_via_alias(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);skill=self.skill(root/'custom');(home/'.codex').mkdir()
            (home/'.codex/config.toml').write_text('[[skills.config]]\npath = '+json.dumps(str(skill))+'\nenabled = false\n')
            result=self.sync(home,config,skill);self.assertEqual(result['registrations_created'],0)
            self.assertFalse((skill.parent/'agents/openai.yaml').exists())
    def test_unrelated_project_read_cannot_block_global_install(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as t:
            root=Path(t);home,config=self.setup(root);project=root/'project';(project/'.git').mkdir(parents=True)
            blocked=self.skill(project/'custom/remote-project')
            self.sync(home,config,blocked)
            installed=self.skill(home/'.agents/skills/new-global')
            read=Path.read_text
            def guarded(path,*args,**kwargs):
                if path.name=='SKILL.md' and path.resolve()==blocked.resolve():
                    self.fail('A global install attempted to read an unrelated project')
                return read(path,*args,**kwargs)
            with patch.object(Path,'read_text',guarded):
                result=self.sync(home,config,installed)
            self.assertEqual(result['policy_updates'],1)
            self.assertEqual(result['skipped_skills'],0)

if __name__=='__main__':unittest.main()
