import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.project_sync import sync_tick
from capreg.projects import list_projects


class ProjectSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.private = self.root/'private'
        self.private.mkdir(mode=0o700)
        self.state = self.private/'projects.json'
        self.a = self.root/'a'
        self.b = self.root/'b'
        self.a.mkdir(); self.b.mkdir()
        self.source = self.private/'claude.json'
        self.source.write_text(json.dumps({'projects':{str(self.a):{'trust':True}}}))
        self.config = self.private/'sources.json'
        self.config.write_text(json.dumps({'schemaVersion':1,'sources':[
            {'kind':'file','format':'claude-local','path':str(self.source)},
            {'kind':'opencode','version':'opencode-v2','endpoint':'http://127.0.0.1:1234'}]}))
        self.pin = hashlib.sha256(self.config.read_bytes()).hexdigest()

    def test_incremental_union_without_native_writes_or_deletion(self):
        with patch('capreg.project_sync._opencode_list',return_value=[]):
            self.assertEqual(sync_tick(self.config,self.pin,self.state)['added'],1)
            self.assertFalse(sync_tick(self.config,self.pin,self.state)['changed'])
        self.source.write_text('{"projects":{}}')
        with patch('capreg.project_sync._opencode_list',return_value=[
                {'id':'b','canonical':str(self.b),'name':'B'}]):
            self.assertEqual(sync_tick(self.config,self.pin,self.state)['added'],1)
        self.assertEqual(len(list_projects(self.state)['projects']),2)
        self.assertNotIn('trust',self.state.read_text())

    def test_source_failure_and_config_drift_preserve_catalog(self):
        with patch('capreg.project_sync._opencode_list',return_value=[]):
            sync_tick(self.config,self.pin,self.state)
        before = self.state.read_bytes()
        with patch('capreg.project_sync._opencode_list',side_effect=RegistryError('offline')):
            with self.assertRaises(RegistryError):
                sync_tick(self.config,self.pin,self.state)
        self.assertEqual(self.state.read_bytes(),before)
        self.config.write_text('{}')
        with self.assertRaises(RegistryError):
            sync_tick(self.config,self.pin,self.state)
