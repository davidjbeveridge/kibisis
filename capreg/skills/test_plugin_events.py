import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
HERE=Path(__file__).resolve().parent

@unittest.skipUnless(sys.platform=='darwin' and shutil.which('swiftc'),'Native macOS FSEvents helper')
class PluginEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build=tempfile.TemporaryDirectory(prefix='skillq-events-build-')
        cls.binary=Path(cls.build.name)/'skill-events'
        subprocess.run(['swiftc','-O',str(HERE/'SkillEvents.swift'),'-o',str(cls.binary)],capture_output=True,check=True)
    @classmethod
    def tearDownClass(cls):cls.build.cleanup()
    def classify(self,home,roots,path,kind='file'):
        config=home/'.config/skill-directory/config.json';config.parent.mkdir(parents=True,exist_ok=True)
        config.write_text(json.dumps({'plugin_roots':[{'name':'plugin/test','path':str(root)} for root in roots]}))
        events=home/'events.json';events.write_text(json.dumps([{'path':str(path),'kind':kind}]))
        output=subprocess.run([str(self.binary),str(home),sys.executable,str(HERE/'skillq.py'),'--classify-events',str(events)],capture_output=True,text=True,check=True)
        return json.loads(output.stdout)
    def test_active_runtime_cache_policy_reset_is_not_ignored(self):
        with tempfile.TemporaryDirectory(prefix='skillq-events-') as temp:
            home=Path(temp);root=home/'.cache/codex-runtimes/runtime/plugins/documents/skills'
            result=self.classify(home,[root],root/'documents/agents/openai.yaml')
            self.assertEqual(result,{'paths':[str(root)],'refresh_plugins':False})
    def test_arriving_whole_plugin_version_directory_is_detected(self):
        with tempfile.TemporaryDirectory(prefix='skillq-events-') as temp:
            home=Path(temp);old=home/'.codex/plugins/cache/market/plugin/1/skills';version=old.parent.parent/'2';(version/'skills').mkdir(parents=True)
            result=self.classify(home,[old],version,'directory')
            self.assertEqual(result,{'paths':[str(version/'skills')],'refresh_plugins':True})
    def test_policy_writes_do_not_refresh_again_even_before_snapshot_catches_up(self):
        with tempfile.TemporaryDirectory(prefix='skillq-events-') as temp:
            home=Path(temp);old=home/'.codex/plugins/cache/market/plugin/1/skills';new=old.parent.parent/'2/skills'
            for roots in [[old],[new]]:
                result=self.classify(home,roots,new/'sample/agents/openai.yaml')
                self.assertEqual(result,{'paths':[str(new)],'refresh_plugins':False})
    def test_unrelated_package_cache_is_still_ignored(self):
        with tempfile.TemporaryDirectory(prefix='skillq-events-') as temp:
            home=Path(temp);root=home/'.cache/codex-runtimes/runtime/plugins/documents/skills'
            result=self.classify(home,[root],home/'.cache/unrelated/SKILL.md')
            self.assertEqual(result,{'paths':[],'refresh_plugins':False})

if __name__=='__main__':unittest.main()
