import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.kib_install import install, rollback, doctor, launcher


class KibInstallTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        self.source=self.home/'source'
        self.source.mkdir()
        repo=Path(__file__).resolve().parents[1]
        shutil.copytree(repo/'capreg',self.source/'capreg',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        (self.source/'bin').mkdir()
        shutil.copy2(repo/'bin/kib',self.source/'bin/kib')
        shutil.copy2(repo/'package.json',self.source/'package.json')
        env=patch.dict(os.environ,{'HOME':str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def test_install_upgrade_and_rollback(self):
        first=install(self.source)
        self.assertTrue(first['changed'])
        self.assertFalse(install(self.source)['changed'])
        self.assertTrue(doctor()['releaseVerified'])
        result=subprocess.run([str(launcher()),'--version'],capture_output=True,text=True,check=True)
        self.assertEqual(result.stdout.strip(),first['version'])
        file=self.source/'capreg/kib.py'
        file.write_text(file.read_text()+'\n# new source revision\n')
        second=install(self.source)
        self.assertTrue(second['changed'])
        self.assertNotEqual(first['release'],second['release'])
        self.assertEqual(rollback()['release'],first['release'])
        self.assertEqual(doctor()['current'],first['release'])

    def test_refuse_foreign_launcher_without_native_edits(self):
        path=launcher()
        path.parent.mkdir(parents=True)
        path.write_text('unrelated command')
        with self.assertRaises(RegistryError):
            install(self.source)
        self.assertEqual(path.read_text(),'unrelated command')

    def test_legacy_config_left_intact(self):
        config=self.home/'.config/skill-directory/config.json'
        config.parent.mkdir(parents=True)
        config.write_text('{"roots":[],"exclude":[]}')
        before=config.read_bytes()
        install(self.source)
        self.assertEqual(config.read_bytes(),before)
        self.assertFalse((self.home/'.codex').exists())

    def test_registry_latest_check_and_equal_version(self):
        install(self.source)
        from capreg import kib_install as module
        with patch.object(module.shutil,'which',return_value='/fixture/npm'), \
             patch.object(module,'_npm_latest',return_value=module.__version__), \
             patch.object(module.subprocess,'run') as run:
            self.assertFalse(module.upgrade(check=True)['updateAvailable'])
            self.assertFalse(module.upgrade()['changed'])
            run.assert_not_called()

    def test_registry_latest_resolves_exact_version_outside_project(self):
        from capreg import kib_install as module
        install(self.source)
        current=module.doctor()['current']
        version=module.__version__.rsplit('.',1)[0]+'.'+str(int(module.__version__.rsplit('.',1)[1])+1)
        new=version+'-'+'a'*64
        with patch.object(module.shutil,'which',return_value='/fixture/npm'), \
             patch.object(module,'doctor',side_effect=[{'current':current},{'current':new}]), \
             patch.object(module,'_npm_latest',return_value=version), \
             patch.object(module.subprocess,'run') as run:
            result=module.upgrade()
            self.assertTrue(result['changed'])
            args=run.call_args.args[0]
            self.assertIn('--package='+module.PACKAGE+'@'+version,args)
            self.assertIn('--ignore-scripts',args)
            self.assertNotEqual(run.call_args.kwargs['cwd'],str(Path.cwd()))
