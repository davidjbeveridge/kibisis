import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.core import RegistryError,canonical,resolve
from capreg.managed import approve,fingerprint,initialize,launch,prepare
from capreg.marketplace import build
from capreg.operations import digest


class ManagedClients(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.state=self.root/'ledger.json';initialize(self.state)
        skill=self.root/'source/SKILL.md';skill.parent.mkdir();skill.write_text('# Approved single-file skill\nUse concrete words.')
        entry={'kind':'skill','title':'Shared','portability':'portable','locator':'file:'+str(skill),
               'provenance':{'source':'test','method':'reviewed'}}
        self.doc=resolve([{'schemaVersion':1,'layer':'global','capabilities':{'skill.shared':entry},
                         'profiles':{'auto':{'harness':'codex','expose':[],'approvedInstalled':True}}}])
        self.registry=self.root/'registry.json';self.registry.write_text(canonical(self.doc))
        approve(self.doc,self.state,'skill.shared',['codex','opencode'],'David',fingerprint(entry))
        self.binary=self.root/'client';self.binary.write_text('#!'+sys.executable+'\nprint("1.19.5")\n');self.binary.chmod(0o700)
        self.sdk=self.root/'node_modules/@modelcontextprotocol/sdk'
        for name in ('server/mcp.js','server/stdio.js','client/index.js','client/stdio.js'):
            f=self.sdk/'dist/esm'/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_text('// SDK fixture')
        zod=self.sdk.parent.parent/'zod/index.js';zod.parent.mkdir();zod.write_text('// fixture')

    def prepare(self,client='codex'):
        self.doc['profiles']['auto']['harness']=client;self.registry.write_text(canonical(self.doc))
        with patch('capreg.runtime.mcp_command',return_value=['/node','server','sdk','python','auto',str(self.registry)]),patch('capreg.clients.opencode_config',return_value={'mcp':{},'autoupdate':False}):
            return prepare(self.doc,[self.registry],self.state,client,'auto',self.sdk,self.binary,self.root/'setup')

    def test_create_only_setup_and_version_constraints(self):
        self.prepare()
        with self.assertRaises(RegistryError):self.prepare()
        self.assertFalse((self.root/'setup/codex-home/auth.json').exists())
        self.binary.write_text('#!'+sys.executable+'\nprint("2.0.0")\n')
        self.doc['profiles']['auto']['harness']='opencode'
        with self.assertRaises(RegistryError):prepare(self.doc,[self.registry],self.state,'opencode','auto','/sdk',self.binary,self.root/'v2')
        self.assertFalse((self.root/'v2').exists())

    def test_opencode_launcher_owns_xdg_and_replaces_process(self):
        result=self.prepare('opencode');manifest=Path(result['directory'])/'manifest.json'
        with patch('capreg.clients.opencode_config',return_value={'mcp':{}}),patch('os.chdir'),patch('os.execve') as execute,patch.dict(os.environ,{'OPENCODE_CONFIG':'/existing/native.json'}):
            launch(manifest,['run','Hello'])
        args=execute.call_args.args
        self.assertEqual(args[2]['OPENCODE_CONFIG'],'/existing/native.json');self.assertEqual(args[1][1:],['run','Hello'])
        self.assertEqual(args[2]['XDG_CONFIG_HOME'],str(self.root/'setup/config'))

    def test_codex_environment_binding_is_explicit_and_no_auth_copied(self):
        result=self.prepare();manifest=Path(result['directory'])/'manifest.json'
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']),patch('os.chdir'),patch('os.execve') as execute:
            launch(manifest,['login','status'])
        import tomllib
        config=tomllib.loads((self.root/'setup/codex-home/config.toml').read_text())
        self.assertEqual(config['mcp_servers']['capability_registry']['env']['CAPREG_MACHINE_STATE'],str(self.state))
        self.assertEqual(execute.call_args.args[2]['CODEX_HOME'],str(self.root/'setup/codex-home'))

    def test_marketplace_install_uses_only_generated_independent_home(self):
        setup=self.prepare()['directory']
        with patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'{}','')) as run:
            result=build(setup,True)
        self.assertTrue(result['installed']);self.assertTrue(result['registered'])
        for call in run.call_args_list:self.assertEqual(call.kwargs['env']['CODEX_HOME'],str(self.root/'setup/plugin-home'))
        self.assertFalse((self.root/'setup/plugin-home/auth.json').exists())
        with self.assertRaises(RegistryError):build(setup,True)

    def test_resource_skills_are_not_silently_incompletely_packaged(self):
        setup=self.prepare()['directory'];(self.root/'source/resource.txt').write_text('Unpackaged resource')
        with self.assertRaises(RegistryError):build(setup)

    def test_reviewed_resource_trees_survive_native_packaging(self):
        setup=self.prepare()['directory'];resource=self.root/'source/references/info.txt';resource.parent.mkdir();resource.write_text('Reviewed resource')
        state=json.loads(self.state.read_text());receipt=state['approvals']['skill.shared'];receipt['files'][str(resource)]=digest(resource)
        receipt['trees']={str(self.root/'source'):['SKILL.md','references/info.txt']};self.state.write_text(canonical(state))
        result=build(setup)
        copied=Path(result['source'])/'plugins/registry-shared-skills/skills/skill-shared/references/info.txt'
        self.assertEqual(copied.read_text(),resource.read_text())

    def test_proof_attribution_never_grants_trust_and_rejects_drift(self):
        from capreg.status import client_status,bind_proof
        setup=self.prepare()['directory'];proof=self.root/'proof.json'
        m=json.loads((Path(setup)/'manifest.json').read_text())
        proof.write_text(canonical(bind_proof(m,{'verified':True,'entries':[{'id':'skill.shared','verified':True}]},'native-harness')))
        before=self.state.read_bytes();self.assertEqual(client_status(setup,[proof])['verifiedCount'],1)
        self.assertEqual(self.state.read_bytes(),before)
        (self.root/'source/SKILL.md').write_text('Changed after proof')
        status=client_status(setup,[proof]);self.assertEqual(status['verifiedCount'],0);self.assertEqual(status['blockedCount'],1)

    def test_native_installer_refuses_unreviewed_package_additions(self):
        setup=self.prepare()['directory']
        def first_action(*args,**kwargs):
            file=Path(setup)/'marketplace/plugins/registry-shared-skills/hooks/unreviewed.js'
            file.parent.mkdir();file.write_text('Unreviewed extra code')
            return subprocess.CompletedProcess([],0,'{}','')
        with patch('subprocess.run',side_effect=first_action) as run:
            with self.assertRaises(RegistryError):build(setup,True)
        self.assertEqual(run.call_count,1)

    def test_codex_harness_owned_inference_edits_are_preserved(self):
        self.prepare()
        manifest=self.root/'setup/manifest.json'
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']),patch('os.chdir'),patch('os.execve'):
            launch(manifest,['login','status'])
        file=self.root/'setup/codex-home/config.toml'
        owned='model = "operator-model"\nmodel_provider = "operator"\n'+file.read_text()+'\n[model_providers.operator]\nbase_url = "https://operator.invalid/v1"\nenv_key = "OPERATOR_KEY"\n'
        file.write_text(owned)
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']),patch('os.chdir'),patch('os.execve'):
            launch(manifest,['login','status'])
        self.assertEqual(file.read_text(),owned)

    def test_opencode_managed_launch_preserves_operator_inline_inference_without_export(self):
        self.prepare('opencode')
        supplied={'model':'operator/model','provider':{'native':{'options':{'baseURL':'https://operator.invalid/v1','apiKey':'{env:OPERATOR_KEY}'}}}}
        preview=(self.root/'setup/config.preview.json').read_bytes()
        with patch('capreg.clients.opencode_config',return_value={'mcp':{}}),patch('os.chdir'),patch('os.execve') as execute,patch.dict(os.environ,{'OPENCODE_CONFIG_CONTENT':json.dumps(supplied),'OPENCODE_CONFIG':'/operator/owned.json'}):
            launch(self.root/'setup/manifest.json',['run','synthetic'])
        env=execute.call_args.args[2]
        merged=json.loads(env['OPENCODE_CONFIG_CONTENT'])
        self.assertEqual(merged['model'],supplied['model']);self.assertEqual(merged['provider'],supplied['provider'])
        self.assertEqual(env['OPENCODE_CONFIG'],'/operator/owned.json')
        self.assertEqual((self.root/'setup/config.preview.json').read_bytes(),preview)


    def test_codex_inference_ownership_does_not_relax_managed_safety(self):
        self.prepare();manifest=self.root/'setup/manifest.json'
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']),patch('os.chdir'),patch('os.execve'):
            launch(manifest,['login','status'])
        file=self.root/'setup/codex-home/config.toml'
        file.write_text(file.read_text().replace('sandbox_mode = "read-only"','sandbox_mode = "danger-full-access"'))
        before=file.read_bytes()
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']),patch('os.execve') as execute:
            with self.assertRaisesRegex(RegistryError,'safety'):
                launch(manifest,['login','status'])
        execute.assert_not_called();self.assertEqual(file.read_bytes(),before)


    def test_explicit_proposal_queue_is_bound_locally_without_changing_profile_permission(self):
        self.doc['profiles']['auto']['harness']='codex';self.registry.write_text(canonical(self.doc))
        queue=self.root/'operator-queue'
        with patch('capreg.runtime.mcp_command',return_value=['/node','server']):
            prepare(self.doc,[self.registry],self.state,'codex','auto',self.sdk,self.binary,self.root/'setup',runtime_env={'CAPREG_PROPOSAL_DIR':str(queue)})
        preview=json.loads((self.root/'setup/config.preview.json').read_text())
        self.assertEqual(preview['mcp_servers']['capability_registry']['env']['CAPREG_PROPOSAL_DIR'],str(queue))
        self.assertNotIn('canPropose',self.doc['profiles']['auto'])


if __name__=='__main__':unittest.main()
