import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.learning import prepare, propose
from capreg.promotion import promotion_plan, promote, rollback
from capreg.skill_release import publish, inspect_release, deploy, sync_tick
from capreg.skills import skillq as engine


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        home = patch.object(engine,'HOME',self.root)
        home.start()
        self.addCleanup(home.stop)
        self.cache = self.root/'.cache'
        self.cache.mkdir(mode=0o700)
        self.exchange = self.root/'exchange'
        self.exchange.mkdir(mode=0o700)
        self.recovery = self.cache/'recovery'
        self.recovery.mkdir(mode=0o700)
        self.source = self.root/'pdf'
        self.source.mkdir()
        self.original = '---\nname: pdf\ndescription: Extract document tables\n---\nOriginal body.\n'
        (self.source/'SKILL.md').write_text(self.original)
        (self.source/'data.txt').write_text('unchanged')
        self.receiver = self.root/'peer'/'pdf'
        self.receiver.parent.mkdir()
        shutil.copytree(self.source,self.receiver)
        ws = self.cache/'workspace'
        prepared = prepare(self.source,[],ws)
        art = self.cache/'best.md'
        art.write_text('Better instructions.\n')
        evidence = self.cache/'evidence.json'
        evidence.write_text('{"fixture":true}')
        candidate = ws/'proposals'/'one'
        p = propose(ws,prepared['workspaceSha256'],'skillopt',art,sha(art),candidate,[evidence])
        eval_file = self.cache/'eval.json'
        eval_file.write_text(json.dumps({'schemaVersion':1,'metric':'execution','datasetSha256':'a'*64,
            'baselineSha256':p['baselineSha256'],'candidateSha256':p['candidateSha256'],
            'evidenceSha256':[sha(evidence)],'tasks':[{'id':'1','baseline':0,'candidate':1},
                                                   {'id':'2','baseline':1,'candidate':1}]}))
        plan = promotion_plan(ws,prepared['workspaceSha256'],candidate,p['proposalSha256'],
                              eval_file,sha(eval_file),self.cache/'plan.json')
        self.receipt = self.cache/'promotion'
        self.applied = promote(plan['plan'],plan['sha256'],self.receipt)

    def test_publish_deploy_and_rollback(self):
        release=publish(self.receipt,self.applied['receiptSha256'],self.exchange)
        directory,digest=release['release'],release['releaseSha256']
        self.assertNotIn(str(self.source),(Path(directory)/'release.json').read_text())
        self.assertFalse(publish(self.receipt,self.applied['receiptSha256'],self.exchange)['published'])
        self.assertEqual(inspect_release(directory,digest,self.receiver)['status'],'applicable')
        result=deploy(directory,digest,self.receiver,self.recovery/'one')
        self.assertTrue(result['deployed'])
        self.assertEqual((self.source/'SKILL.md').read_bytes(),(self.receiver/'SKILL.md').read_bytes())
        self.assertFalse(deploy(directory,digest,self.receiver,self.recovery/'two')['deployed'])
        self.assertTrue(rollback(result['receipt'],result['receiptSha256'])['changed'])
        self.assertEqual((self.receiver/'SKILL.md').read_text(),self.original)

    def test_pinned_subscription_and_conflict(self):
        release=publish(self.receipt,self.applied['receiptSha256'],self.exchange)
        config=self.root/'subscription.json'
        config.write_text(json.dumps({'schemaVersion':1,'releases':[
            {'releaseSha256':release['releaseSha256'],'target':str(self.receiver)}]}))
        (self.receiver/'data.txt').write_text('local modification')
        self.assertEqual(sync_tick(config,sha(config),self.exchange,self.recovery)['results'][0]['status'],
                         'blocked-review-required')
        self.assertEqual((self.receiver/'SKILL.md').read_text(),self.original)
        (self.receiver/'data.txt').write_text('unchanged')
        self.assertEqual(sync_tick(config,sha(config),self.exchange,self.recovery)['results'][0]['status'],'deployed')
        self.assertEqual(sync_tick(config,sha(config),self.exchange,self.recovery)['results'][0]['status'],'already-current')
        with self.assertRaises(RegistryError):
            sync_tick(config,'0'*64,self.exchange,self.recovery)
