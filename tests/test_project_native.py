import contextlib
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError
from capreg.projects import import_plan, apply_import
from capreg.project_native import (capture_codex, codex_plan, codex_apply, capture_opencode,
                                   opencode_plan, opencode_apply)


class NativeProjectsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.private = self.root/'private'
        self.private.mkdir(mode=0o700)
        self.a = self.root/'one'
        self.b = self.root/'two'
        self.a.mkdir(); self.b.mkdir()
        self.state = self.private/'catalog.json'
        source = self.private/'source.json'
        source.write_text(json.dumps({'projects':[{'name':'One','roots':[str(self.a)]},
                                                  {'name':'Two','roots':[str(self.b)]}]}))
        plan = import_plan(self.state,[('explicit',source)],self.private/'import.json')
        apply_import(plan['plan'],plan['sha256'])
        self.rows = [{'id':'existing','name':'One','roots':[{'path':str(self.a)}],
                      'metadata':{'private':'must-not-leak'}}]
        self.calls=[]
        self.pin='a'*64

    @contextlib.contextmanager
    def server(self,*args):
        def call(method,params):
            self.calls.append((method,params))
            if method == 'project/list':
                return {'data':self.rows,'nextCursor':None}
            if method == 'project/create':
                self.assertNotIn('metadata',params)
                row={'id':'created','name':params['name'],'roots':params['roots']}
                self.rows.append(row)
                return {'project':row}
            raise AssertionError(method)
        yield call

    def test_additive_native_projection_and_snapshot(self):
        with patch('capreg.project_native._codex',self.server):
            capture = capture_codex('/codex',self.pin,str(self.root),self.private/'capture.json')
            self.assertNotIn('must-not-leak',Path(capture['snapshot']).read_text())
            plan = codex_plan(self.state,'/codex',self.pin,str(self.root),self.private/'native-plan.json')
            self.assertEqual(plan['create'],1)
            self.assertFalse(any(m=='project/create' for m,p in self.calls))
            result=codex_apply(plan['plan'],plan['sha256'],self.private/'result.json')
            self.assertEqual(result['created'],1)
            self.assertTrue(result['appServerVerified'])
            self.assertFalse(result['desktopSidebarVerified'])
            self.assertEqual(len([m for m,p in self.calls if m=='project/create']),1)

    def test_native_drift_blocks_apply(self):
        with patch('capreg.project_native._codex',self.server):
            plan=codex_plan(self.state,'/codex',self.pin,str(self.root),self.private/'plan.json')
            self.rows[0]['name']='Edited natively'
            with self.assertRaises(RegistryError):
                codex_apply(plan['plan'],plan['sha256'],self.private/'out.json')
            self.assertFalse(any(m=='project/create' for m,p in self.calls))

    def test_opencode_loopback_only(self):
        for endpoint in ('http://localhost:1234','http://example.com:1234',
                         'http://127.0.0.1:1234/path','http://user@127.0.0.1:1234'):
            with self.subTest(endpoint=endpoint),self.assertRaises(RegistryError):
                capture_opencode(endpoint,'opencode-v2',self.private/'out.json')

    def test_opencode_v2_registration_uses_explicit_location_and_respects_archives(self):
        rows = [{'id':'a','canonical':str(self.a),'name':'One','time':{'archived':123}}]
        calls = []
        def get(endpoint, resource):
            calls.append(resource)
            if resource == '/api/project?archived=true':
                return rows
            if resource == '/api/project':
                return [row for row in rows if row['time'].get('archived') is None]
            self.assertTrue(resource.startswith('/api/location?'))
            row = {'id':'b','canonical':str(self.b),'name':'Two','time':{}}
            rows.append(row)
            return {'directory':str(self.b),'project':row}
        with patch('capreg.project_native._oc_get',side_effect=get):
            plan=opencode_plan(self.state,'http://127.0.0.1:1234',self.private/'oc-plan.json')
            self.assertEqual(plan['register'],1)
            self.assertEqual(plan['skipped'][0]['reason'],'native-project-archived')
            self.assertFalse(any(x.startswith('/api/location?') for x in calls))
            result=opencode_apply(plan['plan'],plan['sha256'],self.private/'oc-result.json')
            self.assertEqual(result['registered'],1)
            self.assertTrue(result['nativeAPIInventoryVerified'])
            self.assertEqual(len([x for x in calls if x.startswith('/api/location?')]),1)
            self.assertEqual(len(json.loads(Path(result['snapshot']).read_text())),1)
