import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import automatic as a
q=a.q
HERE=Path(__file__).resolve().parent


class AutomaticTests(unittest.TestCase):
    def setup_home(self, home):
        config=home/'.config/skill-directory/config.json'
        config.parent.mkdir(parents=True)
        data={'roots':[{'name':'agents','path':str(home/'.agents/skills')}], 'codex_keep':['skill-search','imagegen'], 'plugin_roots':[]}
        config.write_text(json.dumps(data))
        return config,data

    def skill(self, root, name, description='Distinctive project workflow'):
        path=root/name/'SKILL.md'
        path.parent.mkdir(parents=True)
        path.write_text(f'---\nname: {name}\ndescription: {description}\n---\nOriginal body.\n')
        return path

    def env(self, home):
        result=dict(os.environ,HOME=str(home),CODEX_HOME=str(home/'.codex'))
        result.pop('SKILLQ_CONFIG',None)
        return result

    def test_project_discovery_stops_at_git_boundary_and_excludes_siblings(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,data=self.setup_home(home)
            project=home/'src/project';(project/'.git').mkdir(parents=True)
            cwd=project/'subdir';cwd.mkdir()
            self.skill(project/'.agents/skills','project-only')
            self.skill(home/'src/.agents/skills','outside-git-root')
            self.skill(home/'src/sibling/.agents/skills','sibling-only')
            self.skill(home/'.agents/skills','global-only')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                entries,_=q.catalog(data,cwd=cwd)
                self.assertEqual({e['name'] for e in entries},{'project-only','global-only'})
                result=a.auto_sync(cwd,source='manual')
                self.assertEqual(result['policy_updates'],2)
                self.assertFalse((home/'src/sibling/.agents/skills/sibling-only/agents/openai.yaml').exists())
                self.assertFalse(a.auto_sync(cwd)['policy_updates'])

    def test_project_same_name_as_global_core_is_still_explicit_only(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,_=self.setup_home(home)
            project=home/'project';project.mkdir()
            local=self.skill(project/'.agents/skills','imagegen')
            global_skill=self.skill(home/'.agents/skills','imagegen')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                a.auto_sync(project)
            self.assertIn('allow_implicit_invocation: false',(local.parent/'agents/openai.yaml').read_text())
            self.assertFalse((global_skill.parent/'agents/openai.yaml').exists())

    def test_scoped_operator_disable_is_preserved(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,_=self.setup_home(home);project=home/'project'
            skill=self.skill(project/'.agents/skills','disabled')
            (project/'.codex').mkdir()
            (project/'.codex/config.toml').write_text('[[skills.config]]\npath = '+json.dumps(str(skill))+'\nenabled = false\n')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                a.auto_sync(project)
            self.assertFalse((skill.parent/'agents/openai.yaml').exists())

    def test_npx_argument_detection(self):
        for args in [['skills','add','repo'],['-y','skills@latest','add','repo','-g'],['--offline','--package=skills@1.5.26','skills','add','local'],['-p','skills','--','skills','update']]:
            self.assertTrue(a.is_skills_install(args),args)
        for args in [['echo','skills','add'],['skills','--help'],['vite','build'],[]]:
            self.assertFalse(a.is_skills_install(args),args)
        self.assertFalse(a.is_skills_install(['skills', 'experimental_install', '--force', '--dry-run']))

    def test_plugin_refresh_updates_exact_roots_and_new_version_policy(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,data=self.setup_home(home)
            old=home/'.codex/plugins/cache/market/plugin/1/skills'
            new=home/'.codex/plugins/cache/market/plugin/2/skills'
            skill=self.skill(new,'updated-plugin')
            data['plugin_roots']=[{'name':'plugin/market/plugin','path':str(old)}];config.write_text(json.dumps(data))
            roots=[{'name':'plugin/market/plugin','path':str(new)}]
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config),patch.object(q,'installed_plugins',return_value=roots) as native:
                result=a.auto_sync(home,[str(new)],source='manual',refresh_plugins=True)
            native.assert_called_once()
            self.assertFalse(result['plugin_refresh_error'])
            self.assertEqual(json.loads(config.read_text())['plugin_roots'],roots)
            self.assertIn('allow_implicit_invocation: false',(skill.parent/'agents/openai.yaml').read_text())
            self.assertEqual(result['registrations_created'],0)

    def test_regular_installs_skip_native_refresh_and_failed_refresh_still_repairs(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,_=self.setup_home(home);project=home/'project'
            first=self.skill(project/'.agents/skills','first')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config),patch.object(q,'installed_plugins') as native:
                a.auto_sync(project,[str(first)])
                native.assert_not_called()
            second=self.skill(project/'.agents/skills','second')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config),patch.object(q,'installed_plugins',side_effect=ValueError('Unavailable')):
                result=a.auto_sync(project,[str(second)],refresh_plugins=True)
            self.assertTrue(result['plugin_refresh_error'])
            self.assertIn('allow_implicit_invocation: false',(second.parent/'agents/openai.yaml').read_text())

    def test_malformed_skill_does_not_block_valid_install(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,_=self.setup_home(home);project=home/'project'
            valid=self.skill(project/'.agents/skills','valid')
            invalid=self.skill(project/'.agents/skills','invalid')
            metadata=invalid.parent/'agents/openai.yaml';metadata.parent.mkdir()
            metadata.write_text('policy: {allow_implicit_invocation: true}\n')
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):
                result=a.auto_sync(project)
            self.assertEqual(result['skipped_skills'],1)
            self.assertIn('allow_implicit_invocation: false',(valid.parent/'agents/openai.yaml').read_text())
            self.assertEqual(metadata.read_text(),'policy: {allow_implicit_invocation: true}\n')

    def test_malformed_plugin_mirror_does_not_block_a_new_skill(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,data=self.setup_home(home)
            valid=self.skill(home/'.agents/skills','valid')
            bad=self.skill(home/'cache/skills','bad')
            (bad.parent/'agents').mkdir();(bad.parent/'agents/openai.yaml').write_text('policy: {allow_implicit_invocation: true}\n')
            data['plugin_roots']=[{'name':'plugin/test','path':str(home/'live/skills'),'policy_paths':[str(home/'cache/skills')]}];config.write_text(json.dumps(data))
            with patch.object(q,'HOME',home),patch.object(q,'CONFIG',config):result=a.auto_sync(home)
            self.assertEqual(result['skipped_skills'],1)
            self.assertIn('allow_implicit_invocation: false',(valid.parent/'agents/openai.yaml').read_text())

    def test_wrapper_is_synchronous_and_preserves_unrelated_arguments_and_exit(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);config,_=self.setup_home(home);project=home/'project';project.mkdir()
            fake=home/'real-npx'
            fake.write_text('#!/usr/bin/env python3\nimport sys,json,pathlib\np=pathlib.Path.cwd()\n(p/"args.json").write_text(json.dumps(sys.argv[1:]))\nif sys.argv[1:3]==["skills","add"]:\n d=p/".agents/skills/fixture"\n d.mkdir(parents=True)\n (d/"SKILL.md").write_text("---\\nname: fixture\\ndescription: A wrapper fixture\\n---\\nOriginal body.\\n")\n print("installed")\nelse: sys.exit(7)\n')
            fake.chmod(0o755)
            (config.parent/'automatic.json').write_text(json.dumps({'real_npx':str(fake)}))
            result=subprocess.run(['python3',str(HERE/'npx_wrapper.py'),'skills','add','local path'],cwd=project,env=self.env(home),capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout,'installed\n')
            policy=project/'.agents/skills/fixture/agents/openai.yaml'
            self.assertIn('allow_implicit_invocation: false',policy.read_text())
            self.assertEqual(json.loads((project/'args.json').read_text()),['skills','add','local path'])
            result=subprocess.run(['python3',str(HERE/'npx_wrapper.py'),'other','argument with spaces'],cwd=project,env=self.env(home),capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,7)
            self.assertEqual(json.loads((project/'args.json').read_text()),['other','argument with spaces'])

    def test_hook_is_quiet_and_status_excludes_payload(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);self.setup_home(home);project=home/'project'
            skill=self.skill(project/'.agents/skills','hook-fixture')
            payload={'hook_event_name':'PostToolUse','cwd':str(project),'tool_input':{'command':'SENSITIVE_VALUE_DO_NOT_LOG'},'tool_response':{'stdout':f'Installed hook-fixture to {skill.parent}\nSENSITIVE_VALUE_DO_NOT_LOG'}}
            result=subprocess.run(['python3',str(HERE/'skillq.py'),'auto-sync','--hook'],input=json.dumps(payload),env=self.env(home),capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout,'')
            self.assertIn('allow_implicit_invocation: false',(skill.parent/'agents/openai.yaml').read_text())
            status=(home/'.local/state/skill-directory/automatic-status.json').read_text()
            self.assertNotIn('SENSITIVE_VALUE',status)
            self.assertNotIn(str(project),status)

    def test_concurrent_processes_preserve_all_recovery_records(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);self.setup_home(home);project=home/'project'
            for index in range(5):self.skill(project/'.agents/skills',f'fixture-{index}')
            processes=[subprocess.Popen(['python3',str(HERE/'skillq.py'),'auto-sync','--cwd',str(project)],env=self.env(home),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(4)]
            for process in processes:
                out,err=process.communicate(timeout=15)
                self.assertEqual(process.returncode,0,err)
            manifest=json.loads((home/'.local/state/skill-directory/installation.json').read_text())
            self.assertEqual(len(manifest['changes']),5)
            self.assertEqual(len({c['path'] for c in manifest['changes']}),5)

    def test_stalled_watcher_deadline_releases_shared_lock(self):
        with tempfile.TemporaryDirectory(prefix='skillq-test-') as temp:
            home=Path(temp);self.setup_home(home)
            code='''import automatic as a,time,types
a.WATCHER_TIMEOUT_SECONDS=1
def stalled(*args,**kwargs):
 with a.q.state_lock():time.sleep(30)
a.auto_sync=stalled
raise SystemExit(a.run_auto(types.SimpleNamespace(source="watcher",hook=False,cwd=None,path=[])))
'''
            env=self.env(home);env['PYTHONPATH']=str(HERE)
            result=subprocess.run(['python3','-c',code],env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,124,result.stderr)
            self.assertIn('timed out',result.stderr)
            # A separate process can immediately use the lock after expiry.
            result=subprocess.run(['python3',str(HERE/'skillq.py'),'auto-sync','--cwd',str(home)],env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main()
