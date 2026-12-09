import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.learning import prepare, propose
from capreg.promotion import promotion_plan, promote, rollback, reach_evaluation
from capreg.skills import skillq as engine


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PromotionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        home = patch.object(engine, 'HOME', self.root)
        home.start()
        self.addCleanup(home.stop)
        self.cache = self.root / '.cache'
        self.cache.mkdir()
        self.live = self.root / 'pdf'
        self.live.mkdir()
        self.skill = self.live / 'SKILL.md'
        self.original = '---\nname: pdf\ndescription: Extract invoice rows\n---\nOriginal body.\n'
        self.skill.write_text(self.original)
        self.skill.chmod(0o640)
        self.resource = self.live / 'resource.txt'
        self.resource.write_text('Resource')
        self.workspace = self.cache / 'workspace'
        self.ws = prepare(self.live, [], self.workspace)
        self.artifact = self.cache / 'best.md'
        self.artifact.write_text('Improved body.\n')
        self.evidence = self.cache / 'evidence.json'
        self.evidence.write_text('{"fixture": true}')
        self.proposal = self.workspace / 'proposals' / 'one'
        self.p = propose(self.workspace, self.ws['workspaceSha256'], 'skillopt',
                         self.artifact, sha(self.artifact), self.proposal, [self.evidence])
        self.evaluation = self.cache / 'evaluation.json'
        self.scores = {'schemaVersion':1, 'metric':'execution', 'datasetSha256':'a'*64,
            'baselineSha256':self.p['baselineSha256'], 'candidateSha256':self.p['candidateSha256'],
            'evidenceSha256':[sha(self.evidence)],
            'tasks':[{'id':'a','baseline':0.5,'candidate':1.0},
                     {'id':'b','baseline':0.5,'candidate':0.5}]}
        self.evaluation.write_text(json.dumps(self.scores))
        self.plan = self.cache / 'plan.json'
        self.receipt = self.cache / 'receipt'

    def make_plan(self):
        return promotion_plan(self.workspace, self.ws['workspaceSha256'], self.proposal,
                              self.p['proposalSha256'], self.evaluation, sha(self.evaluation), self.plan)

    def test_promotion_and_rollback_preserve_resources_and_modes(self):
        plan = self.make_plan()
        self.assertEqual(self.skill.read_text(), self.original)
        result = promote(self.plan, plan['sha256'], self.receipt)
        self.assertTrue(result['promoted'])
        self.assertFalse(result['machineApprovalsChanged'])
        self.assertIn('Improved body.', self.skill.read_text())
        self.assertEqual(stat.S_IMODE(self.skill.stat().st_mode), 0o640)
        self.assertEqual(self.resource.read_text(), 'Resource')
        self.assertTrue(rollback(self.receipt, result['receiptSha256'])['changed'])
        self.assertEqual(self.skill.read_text(), self.original)
        self.assertFalse(rollback(self.receipt, result['receiptSha256'])['changed'])

    def test_regression_equal_scores_and_wrong_evidence_block(self):
        for change in ('regression', 'no-change', 'wrong-evidence'):
            scores = json.loads(json.dumps(self.scores))
            if change == 'regression':
                scores['tasks'][1]['candidate'] = 0.4
            elif change == 'no-change':
                scores['tasks'][0]['candidate'] = 0.5
            else:
                scores['evidenceSha256'] = ['b'*64]
            self.evaluation.write_text(json.dumps(scores))
            with self.subTest(change=change), self.assertRaises(RegistryError):
                self.make_plan()
            self.assertFalse(self.plan.exists())
        self.assertEqual(self.skill.read_text(), self.original)

    def test_stale_plan_and_resource_drift_refuse(self):
        plan = self.make_plan()
        self.resource.write_text('Edited resource')
        with self.assertRaises(RegistryError):
            promote(self.plan, plan['sha256'], self.receipt)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.skill.read_text(), self.original)

    def test_intervening_edit_blocks_rollback(self):
        plan = self.make_plan()
        result = promote(self.plan, plan['sha256'], self.receipt)
        self.skill.write_text(self.skill.read_text() + 'User edit.\n')
        with self.assertRaises(RegistryError):
            rollback(self.receipt, result['receiptSha256'])
        self.assertTrue(self.skill.read_text().endswith('User edit.\n'))

    def test_interrupted_replace_leaves_recoverable_intent(self):
        plan = self.make_plan()
        with patch('capreg.promotion._replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                promote(self.plan, plan['sha256'], self.receipt)
        self.assertEqual(self.skill.read_text(), self.original)
        self.assertFalse(rollback(self.receipt, sha(self.receipt / 'receipt.json'))['changed'])

    def test_reach_report_normalization_and_promotion(self):
        a = {'schema_version':'1.0', 'catalog_id':'all', 'catalog_mode':'all', 'catalog_size':1,
             'provenance':{'runtime':'keyword','model':'keyword','attempts':1},
             'digests':{'queries_digest':'paired', 'corpus_digest':'baseline'},
             'queries':[{'query_id':'q1','text':'extract rows','expected_skill':'pdf','probes':1,'hits':0},
                        {'query_id':'q2','text':'read invoice','expected_skill':'pdf','probes':1,'hits':1}],
             'errors':0, 'scores':{'scored':2,'top1_accuracy':0.5,'trajectory_reachability':0.5}}
        b = json.loads(json.dumps(a))
        b['digests']['corpus_digest'] = 'candidate'
        b['queries'][0]['hits'] = 1
        b['scores'].update(top1_accuracy=1., trajectory_reachability=1.)
        left, right = self.cache / 'left.json', self.cache / 'right.json'
        left.write_text(json.dumps(a))
        right.write_text(json.dumps(b))
        self.artifact.write_text(self.original.replace('Extract invoice rows', 'Extract PDF invoice rows'))
        folder = self.workspace / 'proposals' / 'reach'
        candidate = propose(self.workspace, self.ws['workspaceSha256'], 'reach', self.artifact,
                            sha(self.artifact), folder, [left, right])
        evaluation = self.cache / 'reach-evaluation.json'
        normalized = reach_evaluation(folder, candidate['proposalSha256'], left, right, evaluation)
        self.assertEqual(normalized['gate']['delta'], 0.5)
        self.assertFalse(normalized['gate']['independentlyVerified'])
        plan = promotion_plan(self.workspace, self.ws['workspaceSha256'], folder,
                              candidate['proposalSha256'], evaluation, normalized['sha256'], self.plan)
        promote(self.plan, plan['sha256'], self.receipt)
        self.assertIn('description: Extract PDF invoice rows', self.skill.read_text())
        self.assertIn('Original body.', self.skill.read_text())
