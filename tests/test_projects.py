import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlparse, parse_qs

from capreg.core import RegistryError
from capreg.projects import import_plan, apply_import, list_projects, launch, projection, parse_source


class ProjectsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state_dir = self.root / 'private'
        self.state_dir.mkdir(mode=0o700)
        self.state = self.state_dir / 'projects.json'
        self.a, self.b = self.root / 'A project', self.root / 'backend'
        self.a.mkdir()
        self.b.mkdir()

    def source(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data))
        return path

    def adopt(self, sources, name='plan.json'):
        plan = import_plan(self.state, sources, self.state_dir / name)
        return apply_import(plan['plan'], plan['sha256'])

    def test_union_and_protected_native_fields(self):
        codex = self.source('codex.json', {'data':[{'id':'c1','name':'My app',
            'roots':[{'path':str(self.a)}],'metadata':{'token':'do-not-copy'}}],'nextCursor':None})
        claude = self.source('claude.json', {'projects':{str(self.a):{'hasTrustDialogAccepted':True,
            'mcpServers':{'private':'secret'}},str(self.b):{}}})
        oc = self.source('oc.json', [{'id':'oc1','canonical':str(self.a),'name':'Other title',
            'commands':{'start':'do not execute'},'time':{}},{'id':'global','canonical':'/'}])
        result = self.adopt([('codex-rpc',codex),('claude-local',claude),('opencode-v2',oc)])
        self.assertEqual(result['projects'],2)
        rows = list_projects(self.state)['projects']
        shared = next(p for p in rows if p['name']=='My app')
        self.assertEqual(shared['bindings'],{'codex':'c1','claude':str(self.a),'opencode':'oc1'})
        self.assertNotIn('secret',self.state.read_text())
        self.assertNotIn('do not execute',self.state.read_text())
        self.assertNotIn('hasTrustDialogAccepted',self.state.read_text())
        self.assertEqual(projection(self.state,'opencode')['projects'][0]['status'],'bound')

    def test_multi_root_not_flattened_and_appropriate_launch(self):
        data = self.source('multi.json', {'projects':[{'name':'Multi','roots':[str(self.a),str(self.b)],
                        'harness':'agy','nativeId':'agy-project-1'}]})
        self.adopt([('explicit',data)])
        plan = launch(self.state,'Multi','codex')
        self.assertEqual(plan['argv'],['codex','-C',str(self.a),'--add-dir',str(self.b)])
        self.assertEqual(launch(self.state,'Multi','agy')['argv'],['agy','--project=agy-project-1'])
        with self.assertRaises(RegistryError):
            launch(self.state,'Multi','opencode')
        self.assertEqual(projection(self.state,'opencode')['projects'][0]['status'],'manual-multi-root-setup')

    def test_source_and_catalog_drift_block(self):
        p = self.source('explicit.json', {'projects':[{'name':'A','roots':[str(self.a)]}]})
        plan = import_plan(self.state,[('explicit',p)],self.state_dir/'plan.json')
        p.write_text('{"projects":[]}')
        with self.assertRaises(RegistryError):
            apply_import(plan['plan'],plan['sha256'])
        self.assertFalse(self.state.exists())

    def test_duplicate_native_ids_and_deletion_dont_silently_change_list(self):
        a = self.source('a.json', {'data':[{'id':'x','name':'A','roots':[{'path':str(self.a)}]}]})
        self.adopt([('codex-rpc',a)])
        b = self.source('b.json', {'data':[{'id':'x','name':'B','roots':[{'path':str(self.b)}]}]})
        with self.assertRaises(RegistryError):
            import_plan(self.state,[('codex-rpc',b)],self.state_dir/'conflict.json')
        empty = self.source('empty.json', {'data':[]})
        self.adopt([('codex-rpc',empty)],'next.json')
        self.assertEqual(len(list_projects(self.state)['projects']),1)

    def test_legacy_state_and_deep_link_are_safe(self):
        data = self.source('legacy.json', {'electron-saved-workspace-roots':[str(self.a)],
                     'electron-workspace-root-labels':{str(self.a):'A'}})
        self.adopt([('codex-desktop-legacy',data)])
        link = launch(self.state,'A','opencode-desktop')['argv'][1]
        self.assertEqual(parse_qs(urlparse(link).query)['directory'],[str(self.a)])
        with self.assertRaises(RegistryError):
            parse_source('codex-desktop-legacy', {'local-projects':[]})
        with self.assertRaises(RegistryError):
            parse_source('explicit', {'projects':[{'name':'bad','roots':['/']}]})
        with patch('capreg.projects.subprocess.run') as run:
            launch(self.state,'A','claude')
            run.assert_not_called()
