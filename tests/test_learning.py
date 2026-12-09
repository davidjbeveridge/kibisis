import json
from pathlib import Path
import tempfile
import unittest
import hashlib

from capreg.core import RegistryError
from capreg.learning import prepare, propose, compare_reach


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class LearningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cache = self.root / '.cache'
        self.cache.mkdir()
        self.live = self.root / 'pdf'
        self.live.mkdir()
        self.skill = self.live / 'SKILL.md'
        self.original = '---\nname: pdf\ndescription: Extract PDF tables\nmetadata:\n  owner: user\n---\nOriginal body.\n'
        self.skill.write_text(self.original)
        (self.live / 'resource.txt').write_text('Resource')
        self.rival = self.root / 'docs'
        self.rival.mkdir()
        (self.rival / 'SKILL.md').write_text('---\nname: docs\ndescription: Read documents\n---\nRival.\n')
        self.workspace = self.cache / 'workspace'
        self.prepared = prepare(self.live, [self.rival], self.workspace)

    def stage(self, engine, text, name='proposal'):
        file = self.cache / 'external.md'
        file.write_text(text)
        return propose(self.workspace, self.prepared['workspaceSha256'], engine,
                       file, sha(file), self.cache / name)

    def test_skillopt_body_and_reach_description_import(self):
        p = self.stage('skillopt', 'Better body.\n')
        self.assertFalse(p['evaluationVerified'])
        self.assertEqual(self.skill.read_text(), self.original)
        candidate = self.cache / 'proposal/pdf/SKILL.md'
        self.assertIn('Better body.', candidate.read_text())
        self.assertIn('metadata:\n  owner: user', candidate.read_text())
        self.assertEqual((candidate.parent / 'resource.txt').read_text(), 'Resource')
        reach = self.stage('reach', self.original.replace('Extract PDF tables', 'Extract tabular data from PDF invoices'), 'reach')
        self.assertFalse(reach['activationGranted'])
        self.assertEqual(self.skill.read_text(), self.original)
        self.assertEqual((self.workspace / 'seed.md').read_text(), 'Original body.\n')
        self.assertTrue((self.workspace / 'candidate/skills/docs/SKILL.md').is_file())

    def test_reject_scope_identity_and_unreviewed_candidate(self):
        for engine, candidate in [
                ('reach', self.original.replace('Original body.', 'Bad rewrite.')),
                ('reach', self.original.replace('owner: user', 'owner: other')),
                ('skillopt', self.original.replace('name: pdf', 'name: another')),
                ('skillopt-sleep', self.original.replace('name: pdf', 'name: another'))]:
            with self.subTest(engine=engine), self.assertRaises(RegistryError):
                self.stage(engine, candidate)
        self.assertFalse((self.cache / 'proposal').exists())
        file = self.cache / 'external.md'
        with self.assertRaises(RegistryError):
            propose(self.workspace, self.prepared['workspaceSha256'], 'skillopt',
                    file, '0'*64, self.cache / 'wrong')

    def test_detect_baseline_mutation(self):
        (self.workspace / 'baseline/skills/docs/SKILL.md').write_text('Drifted')
        with self.assertRaises(RegistryError):
            self.stage('skillopt', 'New body.')
        self.assertEqual(self.skill.read_text(), self.original)

    def test_compare_real_reach_report_shape(self):
        a = {'schema_version':'1.0', 'catalog_id':'test', 'catalog_mode':'all', 'catalog_size':2,
             'provenance':{'runtime':'keyword','model':'keyword','attempts':1},
             'digests':{'queries_digest':'queries', 'corpus_digest':'baseline'},
             'queries':[{'query_id':'q1','text':'extract tables','expected_skill':'pdf','probes':1}],
             'errors':0, 'scores':{'scored':1,'top1_accuracy':0.,'trajectory_reachability':0.}}
        b = json.loads(json.dumps(a))
        b['digests']['corpus_digest'] = 'candidate'
        b['scores'].update(top1_accuracy=1., trajectory_reachability=1.)
        left, right = self.cache / 'left.json', self.cache / 'right.json'
        left.write_text(json.dumps(a)); right.write_text(json.dumps(b))
        result = compare_reach(left, right)
        self.assertEqual(result['metrics']['top1_accuracy']['delta'], 1.)
        self.assertFalse(result['activationGranted'])
        self.assertFalse(result['verifiedByRegistry'])
        b['queries'][0]['probes'] = 2
        right.write_text(json.dumps(b))
        with self.assertRaises(RegistryError):
            compare_reach(left, right)
