import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.learning_queue import tick, status, close


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / '.cache' / 'queue'
        self.state.mkdir(parents=True, mode=0o700)
        self.skill = self.root / 'pdf'
        self.skill.mkdir()
        (self.skill / 'SKILL.md').write_text(
            '---\nname: pdf\ndescription: Extract invoice rows\n---\nOriginal body.\n')
        self.spec = self.root / 'schedule.json'
        self.schedule = {'schemaVersion':1, 'jobs':[
            {'id':'pdf', 'engine':'skillopt', 'skill':str(self.skill), 'rivals':[], 'intervalSeconds':3600}]}
        self.spec.write_text(json.dumps(self.schedule))

    def tick(self, now=100, max_jobs=1):
        return tick(self.spec, sha(self.spec), self.state, max_jobs, now)

    def test_due_queue_does_not_repeat_pending_work(self):
        first = self.tick()
        self.assertEqual(len(first['started']), 1)
        job = first['started'][0]
        self.assertEqual(job['status'], 'queued')
        self.assertFalse(self.tick(10000)['started'])
        self.assertTrue((self.state / job['workspaceId'] / 'seed.md').is_file())
        self.assertEqual(status(self.state)['jobs']['pdf']['status'], 'queued')
        result = close(self.state, 'pdf', job['workspaceId'], 'reviewed', 200)
        self.assertEqual(result['nextDue'], 3800)
        self.assertFalse(self.tick(3799)['started'])
        self.assertEqual(len(self.tick(3800)['started']), 1)
        self.assertIn('Original body.', (self.skill / 'SKILL.md').read_text())

    def test_changed_schedule_and_invalid_closure_are_refused(self):
        self.tick()
        with self.assertRaises(RegistryError):
            close(self.state, 'pdf', 'incorrect-workspace', 'reviewed')
        self.schedule['jobs'][0]['intervalSeconds'] = 7200
        self.spec.write_text(json.dumps(self.schedule))
        with self.assertRaises(RegistryError):
            self.tick()

    def test_failure_does_not_retry_until_closed(self):
        with patch('capreg.learning_queue.prepare', side_effect=OSError('test')):
            result = self.tick()
        job = result['started'][0]
        self.assertEqual(job['status'], 'failed')
        self.assertFalse(self.tick(5000)['started'])
        with self.assertRaises(RegistryError):
            close(self.state, 'pdf', job['workspaceId'], 'reviewed')
        close(self.state, 'pdf', job['workspaceId'], 'failed', 200)
        self.assertEqual(self.tick(3800)['started'][0]['status'], 'queued')

    def test_offline_reach_is_only_explicitly_selected(self):
        self.schedule['jobs'][0]['engine'] = 'reach'
        self.schedule['jobs'][0]['offlineReach'] = {
            'executable':'/fixture/reach', 'executableSha256':'a'*64,
            'queries':'/fixture/queries.json', 'queriesSha256':'b'*64}
        self.spec.write_text(json.dumps(self.schedule))
        with patch('capreg.learning_queue._reach_offline', return_value={'mode':'keyword'}) as run:
            self.assertEqual(self.tick()['started'][0]['status'], 'queued')
            run.assert_called_once()
        self.assertEqual(status(self.state)['jobs']['pdf']['offlineBaseline']['mode'], 'keyword')
