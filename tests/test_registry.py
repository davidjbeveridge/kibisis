import contextlib
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from capreg.cli import main
from capreg.core import RegistryError, canonical, codex_toml, load, merge, plan, resolve, route, search, validate
from capreg.importers import import_config, import_data, inventory, safe_url
from capreg.skillq import import_metadata, read_request


def entry(kind, **extra):
    return {'kind':kind, 'title':kind, 'portability':'portable', 'provenance':{'source':'test','method':'fixture'}, **extra}


def fixture():
    return {'schemaVersion':1,'layer':'global','capabilities':{
        'mcp.clean':entry('mcp',command='npx',args=['-y','example-mcp']),
        'provider.personal':entry('provider',auth='native-subscription',accountScope='global'),
        'provider.example-project':entry('provider',auth='reference',accountScope='project:example-project',credentialStatus='missing',secretRefs={'apiKey':'env:EXAMPLE_PROJECT_API_KEY'}),
        'model.personal':entry('model',provider='provider.personal'),
        'model.ta':entry('model',provider='provider.example-project'),
        'route.personal':entry('route',provider='provider.personal',model='model.personal'),
        'route.ta':entry('route',provider='provider.example-project',model='model.ta'),
        'plugin.locked':entry('plugin',nativeHarness='codex',portability='native-only'),
    },'profiles':{'codex':{'harness':'codex','expose':['mcp.clean','plugin.locked']},'paperclip':{'harness':'paperclip','expose':['mcp.clean']}},
    'defaults':{'global':'route.personal','project:example-project':'route.ta'}}


class RegistryTests(unittest.TestCase):
    def test_schema_rejects_unknown_secret_storage(self):
        d=fixture(); d['capabilities']['mcp.clean']['env']={'API_KEY':'sentinel'}
        with self.assertRaises(RegistryError): validate(d)

    def test_schema_rejects_versions_and_wrong_types(self):
        for version in (True,2,'1'):
            d=fixture(); d['schemaVersion']=version
            with self.assertRaises(RegistryError): validate(d)

    def test_schema_reference_pattern(self):
        d=fixture(); d['capabilities']['provider.example-project']['secretRefs']={'apiKey':'literal-secret'}
        with self.assertRaises(RegistryError): validate(d)

    def test_overlay_determinism_and_array_replace(self):
        d=fixture()
        p={'schemaVersion':1,'layer':'project','capabilities':{'mcp.clean':{'args':['reviewed']}},'profiles':{'codex':{'harness':'codex','expose':['mcp.clean']}}}
        m={'schemaVersion':1,'layer':'machine','capabilities':{'mcp.clean':{'command':'/usr/local/bin/tool'}}}
        before=deepcopy(d)
        result=resolve([d,p,m])
        self.assertEqual(result['capabilities']['mcp.clean']['args'],['reviewed'])
        self.assertEqual(result['capabilities']['mcp.clean']['command'],'/usr/local/bin/tool')
        self.assertEqual(d,before)
        self.assertEqual(canonical(result),canonical(resolve([d,p,m])))

    def test_layer_order_and_duplicate_rejected(self):
        d=fixture(); p={'schemaVersion':1,'layer':'project','capabilities':{}}
        for docs in ([p,d],[d,d],[d,dict(p,layer='profile'),p]):
            with self.assertRaises(RegistryError): resolve(docs)

    def test_delete_and_dangling_references(self):
        d=fixture(); p={'schemaVersion':1,'layer':'project','capabilities':{'mcp.clean':{'delete':True}}}
        with self.assertRaises(RegistryError): resolve([d,p])
        d['profiles']={}
        self.assertNotIn('mcp.clean',resolve([d,p])['capabilities'])

    def test_native_only_never_in_portable_export(self):
        d=fixture(); d['capabilities']['plugin.locked']['portability']='native-only'
        result=plan(resolve([d]),'codex','codex')
        self.assertEqual(len(result['native']),1)
        self.assertNotIn('plugin.locked',result['mcpServers'])
        d['capabilities']['plugin.locked'].pop('nativeHarness')
        with self.assertRaises(RegistryError): validate(d)

    def test_missing_project_never_falls_back(self):
        d=resolve([fixture()])
        self.assertEqual(route(d)['provider'],'provider.personal')
        for project in ('example-project','unknown'):
            with self.assertRaises(RegistryError): route(d,project)
        self.assertIsNone(plan(d,'codex','codex','example-project')['route'])

    def test_wrong_account_scope_rejected(self):
        d=fixture(); d['defaults']['project:example-project']='route.personal'
        with self.assertRaises(RegistryError): route(resolve([d]),'example-project')

    def test_env_missing_even_when_marked_configured(self):
        d=fixture(); d['capabilities']['provider.example-project']['credentialStatus']='configured'
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(RegistryError): route(resolve([d]),'example-project')
        with patch.dict(os.environ,{'EXAMPLE_PROJECT_API_KEY':'not-read-or-returned'},clear=True):
            self.assertEqual(route(resolve([d]),'example-project')['provider'],'provider.example-project')

    def test_reference_backend_not_implemented(self):
        d=fixture(); p=d['capabilities']['provider.example-project']; p['credentialStatus']='configured'; p['secretRefs']={'apiKey':'secret://example-project/openai'}
        with self.assertRaises(RegistryError): route(resolve([d]),'example-project')

    def test_deterministic_exports_parse_as_toml(self):
        d=resolve([fixture()]); a=plan(d,'codex','codex'); b=plan(d,'codex','codex')
        self.assertEqual(canonical(a),canonical(b))
        self.assertEqual(tomllib.loads(codex_toml(a))['mcp_servers']['mcp.clean']['args'],['-y','example-mcp'])

    def test_profile_harness_mismatch(self):
        with self.assertRaises(RegistryError): plan(resolve([fixture()]),'paperclip','codex')

    def test_redacts_all_inline_values_and_arguments(self):
        sentinel='DO_NOT_PERSIST_THIS_SENTINEL'
        data={'mcp_servers':{'test':{'command':'npx','args':['--foo',sentinel], 'env':{'KEY':sentinel},'http_headers':{'Authorization':sentinel},'headers':{'X':sentinel},'env_http_headers':{'X':sentinel},'url':'https://example.org/mcp?token='+sentinel,'unknown':sentinel}}}
        result=validate(import_data(data))
        self.assertNotIn(sentinel,canonical(result))
        self.assertNotIn('args',result['capabilities']['mcp.test'])
        result['profiles']={'c':{'harness':'codex','expose':['mcp.test']}}
        self.assertEqual(plan(resolve([result]),'codex','c')['mcpServers'],{})

    def test_urls_conservative(self):
        for value in ('https://a:b@host/mcp','https://host/mcp?x=secret','https://host/secret','https://host/#secret','https://host:invalid/mcp','file:///tmp/file'):
            self.assertIsNone(safe_url(value))
        self.assertEqual(safe_url('http://127.0.0.1:11434/v1'),'http://127.0.0.1:11434/v1')

    def test_references_preserved_without_values(self):
        r=import_data({'mcpServers':{'a':{'url':'https://host/mcp','bearer_token_env_var':'MCP_TOKEN'}}})
        r['profiles']={'c':{'harness':'codex','expose':['mcp.a']}}
        self.assertEqual(plan(resolve([r]),'codex','c')['mcpServers']['mcp.a']['bearer_token_env_var'],'MCP_TOKEN')

    def test_runtime_and_marketplace_native_only(self):
        r=import_data({'mcp_servers':{'paperclip':{'command':'codex-subscription'},'node_repl':{}},'plugins':{'locked':{'marketplace':'official','token':'sentinel'}}})
        self.assertTrue(all(e['portability']=='native-only' for e in r['capabilities'].values()))
        self.assertEqual(r['capabilities']['plugin.locked']['provenance']['marketplace'],'official')
        self.assertNotIn('sentinel',canonical(r))

    def test_provider_import_redaction(self):
        r=import_data({'model_providers':{'x':{'base_url':'https://host/v1?key=sentinel','api_key':'sentinel','env_key':'X_API_KEY'}}})
        self.assertNotIn('sentinel',canonical(r))
        self.assertEqual(r['capabilities']['provider.x']['secretRefs'],{'apiKey':'env:X_API_KEY'})

    def test_denies_credential_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root); (p/'auth.json').write_text('{}'); (p/'config.toml').symlink_to(p/'auth.json')
            for path in (p/'auth.json',p/'config.toml'):
                with self.assertRaises(RegistryError): import_config(path)

    def test_error_never_echoes_source(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'config.toml'; path.write_text('token = "SENTINEL_UNCLOSED')
            out=io.StringIO()
            with contextlib.redirect_stderr(out): self.assertEqual(main(['import-config',str(path)]),2)
            self.assertNotIn('SENTINEL',out.getvalue())

    def test_inventory_does_not_execute_and_counts_links(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'.codex/skills'; p.mkdir(parents=True); (p/'broken').symlink_to('/missing/skill')
            with patch('shutil.which',return_value='/bin/tool'):
                d,report=inventory(root)
            self.assertEqual(report['brokenCodexSkillLinks'],1)
            self.assertEqual(len(d['capabilities']),12)

    def test_skillq_contract_and_search(self):
        d=resolve([import_metadata([{'id':'writer','body':'never-store-this','availability':'missing'}])])
        self.assertNotIn('never-store-this',canonical(d))
        self.assertEqual(list(search(d,'writer')),['skill.writer'])
        self.assertEqual(read_request(d,'skill.writer')['operation'],'read')

    def test_export_never_overwrites(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root); cfg=p/'registry.json'; cfg.write_text(canonical(fixture()))
            target=p/'preview'
            argv=['--config',str(cfg),'export','--client','codex','--profile','codex','--out',str(target)]
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(argv),0)
                before=(target/'plan.json').read_bytes()
                self.assertEqual(main(argv),2)
            self.assertEqual((target/'plan.json').read_bytes(),before)

    def test_obvious_secret_args_rejected(self):
        d=fixture(); d['capabilities']['mcp.clean']['args']=['--api-key','secret']
        with self.assertRaises(RegistryError): validate(d)


    def test_native_overlay_cannot_change_portability(self):
        d=fixture(); p={'schemaVersion':1,'layer':'project','capabilities':{'plugin.locked':{'portability':'portable'}}}
        with self.assertRaises(RegistryError): resolve([d,p])

    def test_native_model_selection_import(self):
        d=resolve([import_data({'model':'example-model'})])
        self.assertEqual(route(d)['mode'],'native-subscription')
        self.assertFalse(route(d)['verifiedTraffic'])

    def test_marketplace_identity_preserved(self):
        d=import_data({'plugins':{'sample@official':{'enabled':True}}})
        e=d['capabilities']['plugin.sample@official']
        self.assertEqual(e['provenance']['pluginId'],'sample@official')
        self.assertEqual(e['provenance']['marketplace'],'official')

    def test_provider_contract_required(self):
        d=fixture(); del d['capabilities']['provider.personal']['auth']
        with self.assertRaises(RegistryError): validate(d)

    def test_all_file_readers_refuse_credential_names(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'auth.json'; path.write_text('[]')
            with self.assertRaises(RegistryError): load(path)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(['import-skillq',str(path)]),2)

if __name__=='__main__': unittest.main()
