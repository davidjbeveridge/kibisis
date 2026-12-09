import json
from pathlib import Path
import tempfile
import unittest

from capreg.core import RegistryError, canonical, merge, resolve
from capreg.library import adopt_library, plan_library
from capreg.managed import approved_entries, initialize
from capreg.operations import digest


class Library(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.library=self.root/'skills'
        self.skill=self.library/'writer/SKILL.md';self.skill.parent.mkdir(parents=True)
        self.skill.write_text('# Writer\nRead the existing resource.');self.skill.chmod(0o644)
        self.resource=self.skill.parent/'resource.txt';self.resource.write_text('Original resource');self.resource.chmod(0o644)
        self.manifest=self.root/'manifest.json';self.manifest.write_text(canonical({'schemaVersion':1,'records':[
            {'name':'writer','files':{'SKILL.md':digest(self.skill),'resource.txt':digest(self.resource)},
             'modes':{'SKILL.md':420,'resource.txt':420}}]}))
        self.doc=resolve([{'schemaVersion':1,'layer':'global','capabilities':{'skill.writer':{
            'kind':'skill','title':'Writer','portability':'portable','locator':'skillq:agents/writer',
            'provenance':{'source':'existing-library','method':'metadata'}}},
            'profiles':{'auto':{'harness':'codex','expose':[],'approvedInstalled':True}}}])
        self.state=self.root/'machine.json';initialize(self.state)

    def plan(self):return plan_library(self.doc,self.manifest,self.library,digest(self.manifest))

    def adopt(self,plan):
        path=self.root/'plan.json';path.write_text(canonical(plan));target=self.root/'machine-overlay.json'
        return adopt_library(self.doc,path,digest(path),self.state,target,['codex','opencode','paperclip'],'David'),target

    def test_provenance_review_adopts_resources_without_global_or_native_edits(self):
        plan=self.plan();self.assertEqual(plan['ready'],1)
        result,target=self.adopt(plan);self.assertFalse(result['globalCatalogEdits'])
        doc=merge(self.doc,json.loads(target.read_text()))
        self.assertIn('skill.writer',approved_entries(doc,self.state,'opencode'))
        self.assertEqual(self.doc['capabilities']['skill.writer']['locator'],'skillq:agents/writer')

    def test_changed_or_extra_resources_invalidate_approval(self):
        _,target=self.adopt(self.plan());doc=merge(self.doc,json.loads(target.read_text()))
        extra=self.skill.parent/'new.txt';extra.write_text('Unreviewed')
        self.assertNotIn('skill.writer',approved_entries(doc,self.state,'codex'))
        extra.unlink();self.resource.write_text('Changed')
        self.assertNotIn('skill.writer',approved_entries(doc,self.state,'codex'))

    def test_plan_rejects_changed_provenance_and_reports_changed_install(self):
        with self.assertRaises(RegistryError):plan_library(self.doc,self.manifest,self.library,'0'*64)
        self.resource.write_text('Changed');self.assertEqual(self.plan()['ready'],0)

    def test_changed_catalog_after_review_cannot_be_adopted(self):
        plan=self.plan();self.doc['capabilities']['skill.writer']['title']='Different desired entry'
        with self.assertRaises(RegistryError):self.adopt(plan)

    def test_modes_and_post_review_resource_changes_block_adoption(self):
        plan=self.plan();self.resource.chmod(0o755)
        self.assertEqual(self.plan()['ready'],0)
        with self.assertRaises(RegistryError):self.adopt(plan)


if __name__=='__main__':unittest.main()
