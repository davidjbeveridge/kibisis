import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from capreg.clients import opencode_config,run_client
from capreg.core import RegistryError,canonical
from capreg.managed import initialize,launch,prepare,readiness
from test_operations import doc


class OpenCodeVersions(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.state=self.root/'machine.json';initialize(self.state)
        self.doc=doc();self.doc['profiles']['test']['approvedInstalled']=True
        self.registry=self.root/'registry.json';self.registry.write_text(canonical(self.doc))
        self.binary=self.root/'client';self.version('2.3.2')

    def version(self,value):
        self.binary.write_text('#!'+sys.executable+'\nprint('+repr(value)+')\n');self.binary.chmod(0o700)

    def setup_client(self,major=2):
        with patch('capreg.runtime.mcp_command',return_value=['/node','/registry']),patch('capreg.clients.mcp_command',return_value=['/node','/registry']):
            return prepare(self.doc,[self.registry],self.state,'opencode','test','/sdk',self.binary,self.root/'setup',tool_only=True,opencode_major=major)

    def test_v2_requires_explicit_selection_and_actual_matching_binary(self):
        with self.assertRaises(RegistryError):self.setup_client(1)
        self.assertFalse((self.root/'setup').exists())
        result=self.setup_client(2);manifest=json.loads((Path(result['directory'])/'manifest.json').read_text())
        self.assertEqual(manifest['opencodeMajor'],2);self.assertEqual(manifest['clientVersion'],'2.3.2')

    def test_v2_native_config_is_distinct_and_has_no_v1_plugins(self):
        d=doc()
        with patch('capreg.runtime.mcp_command',return_value=['/node','/server']),patch('capreg.clients.mcp_command',return_value=['/node','/server']):
            result=opencode_config(d,[],'test','/sdk',tool_only=True,major=2)
        self.assertNotIn('provider',result);self.assertNotIn('plugin',result)
        self.assertNotIn('providers',result);self.assertNotIn('model',result)
        self.assertFalse(result['mcp']['servers']['capability_registry']['codemode'])
        self.assertEqual(result['plugins'],[]);self.assertEqual(result['update'],'disable')
        self.assertEqual(result['permissions'][0],{'action':'*','resource':'*','effect':'deny'})

    def test_v1_config_remains_identical_by_default(self):
        with patch('capreg.clients.mcp_command',return_value=['/node','/server']):
            implicit=opencode_config(doc(),[],'test','/sdk')
            explicit=opencode_config(doc(),[],'test','/sdk',major=1)
        self.assertEqual(implicit,explicit);self.assertNotIn('provider',implicit);self.assertIn('plugin',implicit)
        self.assertIn('capability_registry',implicit['mcp'])

    def test_v2_launcher_is_standalone_with_private_home_and_stable_registry_home(self):
        self.setup_client();m=self.root/'setup/manifest.json'
        with patch('capreg.clients.mcp_command',return_value=['/node','/server']),patch('os.chdir'),patch('os.execve') as execute:
            launch(m,['run','hello'])
        args=execute.call_args.args;self.assertEqual(args[1][1:],['--standalone','run','hello'])
        self.assertEqual(args[2]['HOME'],str(self.root/'setup/home'))
        config=json.loads(args[2]['OPENCODE_CONFIG_CONTENT'])
        self.assertEqual(config['mcp']['servers']['capability_registry']['environment']['HOME'],str(Path.home()))

    def test_v2_cannot_attach_or_manage_background_service(self):
        self.setup_client()
        for args in [['run','--server','http://127.0.0.1:1234'],['--server=http://localhost:1'],['service','start']]:
            with patch('capreg.clients.mcp_command',return_value=['/node']),patch('os.execve') as execute:
                with self.assertRaises(RegistryError):launch(self.root/'setup/manifest.json',args)
                execute.assert_not_called()

    def test_version_family_tamper_and_binary_upgrade_fail_closed(self):
        self.setup_client();p=self.root/'setup/manifest.json';m=json.loads(p.read_text());m['opencodeMajor']=1;p.write_text(canonical(m))
        with self.assertRaises(RegistryError):launch(p,['run','hello'])
        m['opencodeMajor']=2;p.write_text(canonical(m));self.version('2.4.0')
        with self.assertRaises(RegistryError):launch(p,['run','hello'])

    def test_old_v1_manifest_does_not_gain_v2_flags_or_home(self):
        self.version('1.19.5');self.setup_client(1);p=self.root/'setup/manifest.json';m=json.loads(p.read_text());m.pop('opencodeMajor');m.pop('runtimeHome');p.write_text(canonical(m))
        previous_home=os.environ.get('HOME')
        with patch('capreg.clients.mcp_command',return_value=['/node']),patch('os.chdir'),patch('os.execve') as execute:
            launch(p,['run','hello'])
        self.assertNotIn('--standalone',execute.call_args.args[1]);self.assertEqual(execute.call_args.args[2].get('HOME'),previous_home)

    def test_v2_never_promotes_a_v1_plugin_approval(self):
        e={'kind':'plugin','portability':'native-only','nativeHarness':'opencode','extensionApi':'opencode-v1-plugin'}
        with patch.dict(os.environ,{'CAPREG_CLIENT_VERSION':'2.3.2'}):self.assertIn('V2 plugin API',readiness(e,None,'opencode'))

    def test_older_invocation_helper_cannot_launch_v2_against_native_user_state(self):
        with patch('subprocess.call') as execute:
            with self.assertRaises(RegistryError):run_client(doc(),[],'test','/sdk','opencode',['hello'],executable=str(self.binary))
        execute.assert_not_called()


if __name__=='__main__':unittest.main()
