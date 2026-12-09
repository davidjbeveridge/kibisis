import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError, canonical, resolve
from capreg.runtime import call_tool, codex_command, codex_probe, mcp_command
from capreg.skillq import SkillqAdapter, live_status

ROOT=Path(__file__).resolve().parents[1]
SDK=Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'


def document():
    def cli(locator, opted=True):
        return {'kind':'cli','title':'local runtime','portability':'portable','provenance':{'source':'test','method':'fixture'},'locator':locator,'versionProbe':opted}
    provenance={'source':'test','method':'fixture'}
    caps={
        'cli.python3':cli(sys.executable), 'cli.node':cli(shutil.which('node') or '/missing/node'),
        'cli.unexposed':cli('/missing/unexposed'), 'cli.unreviewed':cli('/missing/unreviewed',False),
        'provider.native':{'kind':'provider','title':'native','portability':'native-only','nativeHarness':'codex',
                           'auth':'native-subscription','accountScope':'global','provenance':provenance},
        'route.native':{'kind':'route','title':'native','portability':'portable','provider':'provider.native','provenance':provenance}}
    return resolve([{'schemaVersion':1,'layer':'global','capabilities':caps,
                     'profiles':{'local':{'harness':'codex','expose':['cli.python3','cli.node','cli.unreviewed']}},
                     'defaults':{'global':'route.native'}}])


class RuntimeTests(unittest.TestCase):
    def test_existing_python_cli_really_runs(self):
        result=call_tool(document(),'local','cli_version',{'id':'cli.python3'})
        self.assertTrue(result['executed']); self.assertTrue(result['version'].startswith('Python '))

    def test_profile_filter_and_explicit_opt_in(self):
        result=call_tool(document(),'local','capability_search',{})
        self.assertNotIn('cli.unexposed',[e['id'] for e in result['capabilities']])
        for ident in ('cli.unexposed','cli.unreviewed'):
            with self.assertRaises(RegistryError): call_tool(document(),'local','cli_version',{'id':ident})
        with self.assertRaises(RegistryError): call_tool(document(),'local','cli_version',{'id':'cli.python3','args':['do-not-run']})

    def test_unexpected_cli_output_never_escapes(self):
        with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'secret-sentinel','')):
            with self.assertRaises(RegistryError) as ctx: call_tool(document(),'local','cli_version',{'id':'cli.python3'})
        self.assertNotIn('sentinel',str(ctx.exception))

    def test_probe_plan_has_no_security_or_config_writes(self):
        with patch('capreg.runtime.mcp_command',return_value=['node','server.mjs','sdk','python','local','registry.json']):
            command=codex_command(['registry.json'],'local','sdk',codex='/codex')
        self.assertNotIn('--ignore-user-config',command); self.assertIn('--ephemeral',command)
        for arg in command:
            self.assertNotIn('dangerously',arg); self.assertNotIn('auth.json',arg)
        self.assertNotIn('--ignore-rules',command)

    def test_probe_suppresses_native_logs_and_requires_matching_success(self):
        item={'type':'item.completed','item':{'type':'mcp_tool_call','server':'capability_registry','tool':'cli_version','arguments':{'id':'cli.python3'},'status':'completed','error':None,'result':{'isError':False}}}
        completed=subprocess.CompletedProcess([],0,json.dumps(item)+'\nsecret-sentinel\n','secret-sentinel')
        with patch('capreg.runtime.codex_command',return_value=['codex']),patch('subprocess.run',return_value=completed):
            out=codex_probe(document(),['registry.json'],'local','sdk','cli.python3',True)
        self.assertTrue(out['verified']); self.assertNotIn('sentinel',canonical(out))
        item['item']['result']['isError']=True
        with patch('capreg.runtime.codex_command',return_value=['codex']),patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,json.dumps(item),'')):
            self.assertFalse(codex_probe(document(),[],'local','sdk','cli.python3',True)['verified'])

    def test_native_probe_never_uses_personal_billing_for_project(self):
        with patch('capreg.runtime.codex_command',return_value=['codex']),patch('subprocess.run') as run:
            plan=codex_probe(document(), [], 'local', 'sdk', 'cli.python3', project='example-project')
            self.assertFalse(plan['execute']);run.assert_not_called()
            with self.assertRaises(RegistryError):codex_probe(document(), [], 'local', 'sdk', 'cli.python3', model='retired')

    @unittest.skipUnless(SDK.is_dir() and shutil.which('node'), 'existing Paperclip SDK/Node not available; no auto install')
    def test_existing_sdk_client_to_server_to_real_node_cli(self):
        with tempfile.TemporaryDirectory() as root:
            config=Path(root)/'registry.json';config.write_text(canonical(document()))
            result=subprocess.run(['node',str(ROOT/'examples/sdk_client.mjs'),str(SDK),sys.executable,str(ROOT),str(config),'local'],capture_output=True,text=True,check=True,timeout=30)
            out=json.loads(result.stdout)
            self.assertTrue(out['connected']);self.assertTrue(out['unexposedProbeBlocked']);self.assertRegex(out['nodeVersion'],r'^v[0-9]+')


class SkillqProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.exe=Path(self.temp.name)/'skillq-fixture'
        self.exe.write_text('#!'+sys.executable+'\n'+'''import sys,json
op=sys.argv[1]
if op=='metadata': print(json.dumps({'skills':[{'slug':'writer','credentials':'secret-sentinel'}]}))
elif op=='search': print(json.dumps({'skills':[{'slug':'writer'}] if sys.argv[2]=='writing topic' else []}))
elif op=='read': print(json.dumps({'document':{'text':'# Writer\\nUse concrete language.'}}))
else:
 print('secret-sentinel',file=sys.stderr);sys.exit(2)
''');self.exe.chmod(0o700)
        self.contract={'schemaVersion':1,'adapter':'skillq-cli','executable':str(self.exe),'sha256':hashlib.sha256(self.exe.read_bytes()).hexdigest(),
                       'operations':{'metadata':['metadata'],'search':['search','{query}'],'read':['read','{id}']},
                       'output':{'recordsPath':'skills','idField':'slug','bodyPath':'document.text'}}

    def test_real_subprocess_metadata_search_and_read(self):
        adapter=SkillqAdapter(self.contract)
        metadata=adapter.metadata()
        self.assertIn('skill.writer',metadata['capabilities']); self.assertNotIn('sentinel',canonical(metadata))
        self.assertIn('skill.writer',adapter.search('writing topic')['capabilities'])
        self.assertEqual(adapter.search('other')['capabilities'],{})
        self.assertEqual(adapter.read('writer')['body'],'# Writer\nUse concrete language.')
        self.assertFalse(adapter.read('writer')['cached'])

    def test_pinned_executable_and_missing_software(self):
        adapter=SkillqAdapter(self.contract);self.exe.write_text('changed')
        with self.assertRaises(RegistryError): adapter.metadata()
        with self.assertRaises(RegistryError): SkillqAdapter(self.contract)
        self.exe.unlink()
        with self.assertRaises(RegistryError): SkillqAdapter(self.contract)

    def test_fail_closed_on_flags_credentials_and_errors(self):
        adapter=SkillqAdapter(self.contract)
        with self.assertRaises(RegistryError): adapter.search('--delete')
        with self.assertRaises(RegistryError): adapter.read('../auth.json')
        self.contract['operations']['metadata']=['--api-key','bad']
        with self.assertRaises(RegistryError): SkillqAdapter(self.contract)

    def test_skill_body_credentials_are_suppressed(self):
        adapter=SkillqAdapter(self.contract)
        with patch.object(adapter,'_run',return_value={'document':{'text':'api_key=secret-sentinel'}}):
            with self.assertRaises(RegistryError) as ctx: adapter.read('writer')
        self.assertNotIn('sentinel',str(ctx.exception))

    def test_cli_roundtrip_and_no_cached_skill_bodies(self):
        contract=Path(self.temp.name)/'skillq-adapter.json';contract.write_text(canonical(self.contract))
        result=subprocess.run([sys.executable,'-m','capreg','skillq-metadata','--contract',str(contract)],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertIn('skill.writer',json.loads(result.stdout)['capabilities'])
        self.assertEqual(sorted(p.name for p in Path(self.temp.name).iterdir()),['skillq-adapter.json','skillq-fixture'])

    def test_actual_skillq_status_does_not_invoke_binary(self):
        with patch('shutil.which',return_value=None),patch('pathlib.Path.is_file',return_value=False):
            self.assertFalse(live_status()['available'])

if __name__=='__main__':unittest.main()
