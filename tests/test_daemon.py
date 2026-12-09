import hashlib
import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.daemon import tick,status,service_plan


class DaemonTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.state=self.root/'state'
        self.state.mkdir(mode=0o700)
        self.config=self.root/'daemon.json'
        self.config.write_text(json.dumps({'schemaVersion':1,'lanes':{
            'projects':{'config':str(self.root/'projects.json'),'sha256':'a'*64,'state':str(self.root/'catalog.json')},
            'learning':{'schedule':str(self.root/'schedule.json'),'sha256':'b'*64,'state':str(self.root/'queue'),'maxJobs':1}}}))
        self.pin=hashlib.sha256(self.config.read_bytes()).hexdigest()

    def test_failed_lane_does_not_prevent_other_lane(self):
        def run(name,row):
            if name=='projects':
                raise RegistryError('source offline')
            return {'started':[]}
        with patch('capreg.daemon._run',side_effect=run) as call:
            result=tick(self.config,self.pin,self.state)
        self.assertEqual(call.call_count,2)
        self.assertEqual(result['lanes']['projects']['status'],'blocked-review-required')
        self.assertEqual(result['lanes']['learning']['status'],'completed')
        self.assertEqual(status(self.state),result)
        self.assertEqual(result['paidModelCallsRequested'],0)

    def test_unreviewed_configuration_blocked_and_service_preview_only(self):
        with patch('capreg.daemon._run') as run:
            with self.assertRaises(RegistryError):
                tick(self.config,'0'*64,self.state)
            run.assert_not_called()
        result=service_plan(self.config,self.pin,self.state,sys.executable,60,self.state/'service.plist')
        self.assertFalse(result['installed'])
        manifest=plistlib.loads(Path(result['manifest']).read_bytes())
        self.assertEqual(manifest['Label'],'com.capreg.daemon')
        self.assertIn(self.pin,manifest['ProgramArguments'])
        self.assertIn('daemon-tick',manifest['ProgramArguments'])
