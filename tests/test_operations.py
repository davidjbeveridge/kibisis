import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError,canonical,resolve,route,validate
from capreg.operations import atomic_json,digest,edit_registry,execute_cli,inference,read_skill,upstream
from capreg.migration import manifest,migrate
from capreg.runtime import call_tool
from capreg.skillq import import_metadata


def doc():
    p={'source':'unit','method':'explicit'}
    def e(kind,**kw):return {'kind':kind,'title':kind,'portability':'portable','provenance':p,**kw}
    return resolve([{'schemaVersion':1,'layer':'global','capabilities':{
        'cli.python':e('cli',locator=sys.executable,operations={'sum':{'args':['-c','print(17+25)'],'readOnly':True,'timeout':5}}),
        'provider.local':e('provider',accountScope='global',auth='none',protocol='openai',endpoint='http://127.0.0.1:11434/v1'),
        'model.local':e('model',provider='provider.local',remoteId='test-model'),
        'route.local':e('route',provider='provider.local',model='model.local')},
        'defaults':{'global':'route.local'},'profiles':{'test':{'harness':'opencode','expose':['cli.python']}}}])


class Operations(unittest.TestCase):
    def test_useful_fixed_argv(self):
        self.assertEqual(call_tool(doc(),'test','capability_execute',{'id':'cli.python','operation':'sum'})['stdout'],'42\n')
    def test_unexposed_disabled_unknown(self):
        d=doc();d['capabilities']['cli.python']['enabled']=False
        for d2 in [d,{**doc(),'profiles':{'test':{'harness':'opencode','expose':[]}}}]:
            with self.assertRaises(RegistryError):call_tool(d2,'test','capability_execute',{'id':'cli.python','operation':'sum'})
        with self.assertRaises(RegistryError):execute_cli(doc()['capabilities']['cli.python'],'arbitrary')
    def test_no_shell_inputs(self):
        e=doc()['capabilities']['cli.python'];e['operations']['input']={'args':['-c','print(1)','{name}']}
        for value in ['-x','hello; touch /tmp/no','$(id)','a\nb','../x\x00']:
            with self.assertRaises(RegistryError):execute_cli(e,'input',{'name':value})
    def test_failure_and_timeout_no_raw_diagnostics(self):
        e=doc()['capabilities']['cli.python']
        for result in [subprocess.CompletedProcess([],1,'private','private')]:
            with patch('subprocess.run',return_value=result):
                with self.assertRaises(RegistryError) as x:execute_cli(e,'sum')
                self.assertNotIn('private',str(x.exception))
        with patch('subprocess.run',side_effect=subprocess.TimeoutExpired('private',1)):
            with self.assertRaises(RegistryError):execute_cli(e,'sum')
    def test_route_disabled_dependencies(self):
        for ident in ['route.local','provider.local','model.local']:
            d=doc();d['capabilities'][ident]['enabled']=False
            with self.assertRaises(RegistryError):route(d)
    def test_scope_no_personal_fallback(self):
        with self.assertRaises(RegistryError):route(doc(),'project')
        d=doc();d['capabilities']['provider.local']['accountScope']='project:p'
        with self.assertRaises(RegistryError):route(d)
    def test_operations_secret_fields_rejected(self):
        d=doc();d['capabilities']['cli.python']['operations']['sum']['args']=['--api-key','hidden']
        with self.assertRaises(RegistryError):validate(d)
    def test_atomic_preserves_backup_noop_cas(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'registry.json';p.write_text('{"unrelated": 7}\n');old=p.read_bytes();sha=digest(p)
            out=atomic_json(p,{'unrelated':7,'new':1},sha)
            self.assertEqual(Path(out['backup']).read_bytes(),old)
            self.assertFalse(atomic_json(p,{'unrelated':7,'new':1})['changed'])
            with self.assertRaises(RegistryError):atomic_json(p,{},sha)
            q=Path(temp)/'symlink';q.symlink_to(p)
            with self.assertRaises(RegistryError):atomic_json(q,{})
    def test_scoped_disable_and_reenable(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'registry.json';p.write_text(canonical(doc()))
            edit_registry([p],p,ident='cli.python',enabled=False)
            self.assertFalse(json.loads(p.read_text())['capabilities']['cli.python']['enabled'])
            edit_registry([p],p,ident='cli.python',enabled=True)
            self.assertTrue(json.loads(p.read_text())['capabilities']['cli.python']['enabled'])
            self.assertEqual(json.loads(p.read_text())['defaults'],doc()['defaults'])
    def test_skill_read_provenance_and_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'SKILL.md';p.write_text('# Skill\n')
            out=read_skill({'kind':'skill','locator':'file:'+str(p)})
            self.assertEqual(out['sha256'],digest(p));self.assertEqual(out['body'],'# Skill\n')
    def test_upstream_refuses_unreviewed_tool_and_credentials(self):
        e={'kind':'mcp','command':'node','tools':['read']}
        with self.assertRaises(RegistryError):upstream(e,'missing','call','write',{})
        e['secretRefs']={'KEY':'env:KEY'}
        with self.assertRaises(RegistryError):upstream(e,'missing','list')
    def test_native_only_runtime_ownership(self):
        d=doc();d['capabilities']['cli.python'].update(portability='native-only',nativeHarness='codex')
        with self.assertRaises(RegistryError):call_tool(d,'test','capability_execute',{'id':'cli.python','operation':'sum'})
    def test_project_provenance_survives_profile_layer(self):
        from capreg.clients import _scope
        base=doc();project={'schemaVersion':1,'layer':'project','capabilities':{}}
        profile={'schemaVersion':1,'layer':'profile','capabilities':{}}
        merged=resolve([base,project,profile])
        self.assertTrue(merged['resolution']['hasProjectLayer'])
        _scope(merged,None)
        global_profile=resolve([base,profile]);_scope(global_profile,None)
    def test_project_client_scope_is_explicit(self):
        from capreg.clients import _scope
        d=doc();d['layer']='project'
        _scope(d,None)
        _scope(d,'named-project')
        d=doc();d['defaults']['project:p']='route.local'
        _scope(d,None)
    def test_opencode_inline_plugins_preserved(self):
        from capreg.clients import run_client
        previous={'plugin':['existing-plugin','existing-plugin-2'],'permission':{'bash':'ask'},'mcp':{'unrelated':{'enabled':False}}}
        with patch.dict(os.environ,{'OPENCODE_CONFIG_CONTENT':json.dumps(previous)}), patch('capreg.clients.mcp_command',return_value=['/node','server']), patch('subprocess.call',return_value=0) as execute:
            run_client(doc(),[],'test','unused','opencode',['prompt'],executable='/opencode')
            config=json.loads(execute.call_args.kwargs['env']['OPENCODE_CONFIG_CONTENT'])
            self.assertEqual(config['plugin'],previous['plugin'])
            self.assertEqual(config['permission'],previous['permission'])
            self.assertEqual(config['mcp']['unrelated'],previous['mcp']['unrelated'])
    def test_opencode_plugin_union_deduplicated(self):
        from capreg.clients import run_client
        with tempfile.TemporaryDirectory() as temp:
            plugin=Path(temp)/'plugin.mjs';plugin.write_text('export default async()=>({});')
            d=doc();d['capabilities']['plugin.native']={'kind':'plugin','title':'native','portability':'native-only','nativeHarness':'opencode','locator':str(plugin),'provenance':{'source':'unit','method':'explicit'}}
            d['profiles']['test']['expose'].append('plugin.native')
            with patch.dict(os.environ,{'OPENCODE_CONFIG_CONTENT':json.dumps({'plugin':['preserved',plugin.as_uri()]})}), patch('capreg.clients.mcp_command',return_value=['/node','server']), patch('subprocess.call',return_value=0) as execute:
                run_client(d,[],'test','unused','opencode',[],executable='/opencode')
                config=json.loads(execute.call_args.kwargs['env']['OPENCODE_CONFIG_CONTENT'])
                self.assertEqual(config['plugin'],['preserved',plugin.as_uri()])
    def test_qualified_skill_identity_deterministic(self):
        a=import_metadata([{'id':'agents/a'},{'id':'codex/a'}]);b=import_metadata([{'id':'codex/a'},{'id':'agents/a'}])
        self.assertEqual(set(a['capabilities']),set(b['capabilities']));self.assertEqual(len(a['capabilities']),2)


class Migration(unittest.TestCase):
    def setup_tree(self,temp):
        src=Path(temp)/'source';skill=src/'writer';skill.mkdir(parents=True)
        (skill/'SKILL.md').write_text('---\nname: writer\ndescription: Writing\n---\nBody\n')
        (skill/'script.sh').write_text('echo safe\n');(skill/'script.sh').chmod(0o755)
        return src
    def test_copy_idempotence_modes_and_originals(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);before=manifest(source);dest=Path(t)/'library'
            a=migrate(source,dest);b=migrate(source,dest)
            self.assertEqual(a['copiedFiles'],2);self.assertEqual(b['copiedFiles'],0)
            self.assertEqual(manifest(source),before);self.assertEqual((dest/'writer/script.sh').stat().st_mode&0o777,0o755)
    def test_collision_no_partial_copy(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);dest=Path(t)/'library';(dest/'writer').mkdir(parents=True)
            (dest/'writer/script.sh').write_text('different')
            with self.assertRaises(RegistryError):migrate(source,dest)
            self.assertFalse((dest/'writer/SKILL.md').exists());self.assertEqual((dest/'writer/script.sh').read_text(),'different')
    def test_broken_and_external_symlinks(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);(source/'broken').symlink_to('/missing-capreg-skill')
            self.assertEqual(manifest(source)['records'][0]['status'],'broken-symlink')
            (source/'writer/external').symlink_to('/etc/hosts')
            with self.assertRaises(RegistryError):manifest(source)
    def test_repo_metadata_excluded_not_removed(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);(source/'writer/.git').mkdir();(source/'writer/.git/config').write_text('private metadata')
            dest=Path(t)/'library';migrate(source,dest)
            self.assertFalse((dest/'writer/.git').exists());self.assertTrue((source/'writer/.git/config').exists())
    def test_internal_directory_link_materialized(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);(source/'writer/resources').mkdir();(source/'writer/resources/example').write_text('data')
            (source/'writer/alias').symlink_to('resources',target_is_directory=True)
            dest=Path(t)/'library';migrate(source,dest)
            self.assertEqual((dest/'writer/alias/example').read_text(),'data')
            self.assertIn('alias/example',manifest(source)['records'][0]['files'])
    def test_existing_mode_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);dest=Path(t)/'library';migrate(source,dest)
            (dest/'writer/script.sh').chmod(0o644)
            with self.assertRaises(RegistryError):migrate(source,dest)
    def test_changed_provenance_preflight_before_write(self):
        with tempfile.TemporaryDirectory() as t:
            source=self.setup_tree(t);dest=Path(t)/'library';migrate(source,dest)
            (source/'writer/another').write_text('new')
            with self.assertRaises(RegistryError):migrate(source,dest)
            self.assertFalse((dest/'writer/another').exists())

if __name__=='__main__':unittest.main()
