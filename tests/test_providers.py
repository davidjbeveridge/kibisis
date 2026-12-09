from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import unittest
from unittest.mock import patch

from capreg.core import RegistryError, canonical, load, resolve, route
from capreg.providers import provider_plan

ROOT=Path(__file__).resolve().parents[1]


def fixture(project=False, ready=False, responses=False):
    docs=[load(ROOT/'examples/cliproxyapi.global.json')]
    if project:
        docs.append(load(ROOT/'examples/cliproxyapi.project.json'))
    docs.append(load(ROOT/'examples/cliproxyapi.machine.json'))
    if responses:
        docs.append(load(ROOT/'examples/cliproxyapi.responses.profile.json'))
    doc=resolve(docs)
    if ready:
        for name in ('personal','example-project'):
            p=doc['capabilities']['provider.cliproxyapi-'+name]
            p['credentialStatus']='configured';p['upstreamBindingVerified']=True
            m=doc['capabilities']['model.cliproxyapi-'+name]
            m['availability']='available';m['remoteId']='fixture-approved-model'
    return doc


class ProviderTests(unittest.TestCase):
    def test_official_endpoint_adapter_and_missing_setup(self):
        plan=provider_plan(fixture())
        self.assertTrue(plan['deprecated']);self.assertTrue(plan['warnings'])
        for key in ('catalog','inference','authentication','clientConfig','codexToml'):
            self.assertNotIn(key,plan)
        with self.assertRaises(RegistryError):route(fixture())

    def test_project_overlay_selects_separate_identity(self):
        d=fixture(project=True);before=canonical(d)
        self.assertEqual(provider_plan(d,'example-project'),provider_plan(d,'unknown'))
        self.assertEqual(canonical(d),before)
        self.assertNotIn('example-project',canonical(provider_plan(d,'example-project')))

    def test_personal_provider_cannot_satisfy_project_default(self):
        d=fixture(project=True);d['defaults']['project:example-project']='route.cliproxyapi-personal'
        with self.assertRaises(RegistryError):route(d,'example-project')
        self.assertNotIn('route',provider_plan(d,'example-project'))

    def test_scopes_cannot_share_gateway_or_account_or_frontend_ref(self):
        for field in ('endpoint','upstreamIdentity','secretRefs'):
            d=fixture(project=True)
            d['capabilities']['provider.cliproxyapi-example-project'][field]=deepcopy(d['capabilities']['provider.cliproxyapi-personal'][field])
            with self.assertRaises(RegistryError):provider_plan(d,'example-project')

    def test_missing_project_key_never_uses_personal_key(self):
        d=fixture(project=True,ready=True)
        with patch.dict(os.environ,{'CLIPROXYAPI_CLIENT_API_KEY':'personal-sentinel'},clear=True):
            self.assertEqual(route(d)['provider'],'provider.cliproxyapi-personal')
            with self.assertRaises(RegistryError):route(d,'example-project')
            plan=provider_plan(d,'example-project');self.assertTrue(plan['warnings'])
            self.assertNotIn('personal-sentinel',canonical(plan))

    def test_frontend_key_is_not_enough_without_upstream_binding(self):
        d=fixture(ready=True);d['capabilities']['provider.cliproxyapi-personal']['upstreamBindingVerified']=False
        with patch.dict(os.environ,{'CLIPROXYAPI_CLIENT_API_KEY':'sentinel'},clear=True):
            with self.assertRaises(RegistryError):route(d)

    def test_responses_codex_preview_has_reference_no_auth_files_or_flags(self):
        d=fixture(ready=True,responses=True)
        with patch.dict(os.environ,{'CLIPROXYAPI_CLIENT_API_KEY':'never-copy-this-sentinel'},clear=True):
            plan=provider_plan(d,client='codex',profile='codex-cliproxyapi-personal')
        self.assertTrue(plan['deprecated']);self.assertFalse(plan['verifiedTraffic'])
        for forbidden in ('sentinel','env_key','base_url','codexToml','clientConfig','secretRef'):
            self.assertNotIn(forbidden,canonical(plan))

    def test_no_automatic_wire_api_switch_or_secret_backend_resolution(self):
        d=fixture(ready=True)
        self.assertNotIn('codexToml',provider_plan(d,client='codex',profile='codex-cliproxyapi-personal'))
        d=fixture(ready=True,responses=True)
        d['capabilities']['provider.cliproxyapi-personal']['secretRefs']={'apiKey':'secret://personal/cliproxyapi-frontend'}
        plan=provider_plan(d,client='codex',profile='codex-cliproxyapi-personal')
        self.assertNotIn('codexToml',plan);self.assertTrue(plan['warnings'])

    def test_codex_preview_requires_intended_profile_exposure(self):
        d=fixture(ready=True,responses=True)
        self.assertEqual(provider_plan(d,client='codex'),provider_plan(d,client='codex',profile='codex-personal'))
        self.assertNotIn('clientConfig',provider_plan(d,client='codex'))

    def test_determinism_and_no_network(self):
        d=fixture()
        with patch('socket.socket',side_effect=AssertionError('no network')):
            self.assertEqual(canonical(provider_plan(d)),canonical(provider_plan(d)))

    def test_direct_native_escape_route_remains_direct(self):
        docs=[load(ROOT/'examples/cliproxyapi.global.json'),load(ROOT/'examples/direct-native.profile.json')]
        plan=provider_plan(resolve(docs))
        self.assertTrue(plan['deprecated']);self.assertNotIn('route',plan)
        self.assertNotIn('clientConfig',plan)
        self.assertEqual(route(resolve([load(ROOT/'examples/global.json')]))['mode'],'native-subscription')

    def test_cli_plan_is_json_and_no_live_request(self):
        result=subprocess.run([sys.executable,'-m','capreg','--config','examples/cliproxyapi.global.json','--config','examples/cliproxyapi.project.json','provider-plan','--project','example-project'],cwd=ROOT,capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(result.stdout)['inferenceOwner'],'harness/operator')

    def test_supported_direct_api_metadata_remains_distinct(self):
        doc=resolve([load(ROOT/'examples/google-api.direct.json')])
        provider=doc['capabilities']['provider.google-ai-studio']
        self.assertNotIn('adapter',provider)
        self.assertEqual(provider['auth'],'reference')
        self.assertTrue(provider_plan(doc)['deprecated'])
        with self.assertRaises(RegistryError):route(doc)

    def test_schema_rejects_credential_urls_and_upstream_secret_values(self):
        for field,value in [('endpoint','http://127.0.0.1:8317/v1?token=sentinel'),('upstreamToken','sentinel')]:
            d=fixture();d['capabilities']['provider.cliproxyapi-personal'][field]=value
            with self.assertRaises(RegistryError):provider_plan(d)

if __name__=='__main__':unittest.main()
