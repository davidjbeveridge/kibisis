import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
SPEC=importlib.util.spec_from_file_location('saved_codex_proof',Path(__file__).resolve().parents[1]/'examples/verify_saved_codex.py')
MOD=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MOD)

class SavedProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.home=Path(self.tmp.name);(self.home/'.codex').mkdir();(self.home/'local').mkdir();(self.home/'.codex/config.toml').write_text('model="keep-native"\n[mcp_servers.capability_registry]\ncommand="fixture"\n')
        self.events=[{'type':'item.completed','item':{'type':'mcp_tool_call','server':'capability_registry','tool':'capability_execute','arguments':{'id':'cli.registry-peer','operation':'head','inputs':{}},'status':'completed','error':None,'result':{'structuredContent':{'exitCode':0,'stdout':'abc123\n'}}}}, {'type':'item.completed','item':{'type':'mcp_tool_call','server':'fixture-native','tool':'web_status','arguments':{},'status':'completed','error':None,'result':{'content':[{'type':'text','text':'status'}]}}},{'type':'turn.completed'}]
    def run_proof(self,extra=None):
        result=subprocess.CompletedProcess([],0,'\n'.join(json.dumps(e) for e in self.events),'raw-log-sentinel')
        with patch.object(MOD,'ROOT',self.home),patch('pathlib.Path.home',return_value=self.home),patch('sys.argv',['verify','--native-server','fixture-native','--native-tool','web_status',*(extra or [])]),patch('subprocess.run',return_value=result),patch('subprocess.check_output',return_value='abc123\n'),patch('builtins.print'):
            code=MOD.main()
        out=json.loads((self.home/'local/saved-codex-proof.json').read_text());self.assertNotIn('raw-log-sentinel',json.dumps(out));return code,out
    def test_exact_calls_and_truthful_override(self):
        code,out=self.run_proof(['--model','supported-native']);self.assertEqual(code,0);self.assertTrue(out['inferenceOverrides']);self.assertFalse(out['savedDefaultsChanged']);self.assertEqual(out['entrySource'],'saved native configuration')
    def test_wrong_hash_and_iserror_reject(self):
        self.events[0]['item']['result']['structuredContent']['stdout']='wrong';self.assertEqual(self.run_proof()[0],2)
        self.events[0]['item']['result']['structuredContent']['stdout']='abc123\n';self.events[0]['item']['result']['isError']=True;self.assertEqual(self.run_proof()[0],2)
    def test_wrong_server_or_arguments_reject(self):
        self.events[0]['item']['server']='different';self.assertEqual(self.run_proof()[0],2)
        self.events[0]['item']['server']='capability_registry';self.events[0]['item']['arguments']['operation']='other';self.assertEqual(self.run_proof()[0],2)
    def test_unknown_tool_item_reject(self):
        self.events.append({'type':'item.completed','item':{'type':'file_change','status':'completed'}});self.assertEqual(self.run_proof()[0],2)

    def test_schema_diagnostic_cannot_persist_secret_fields(self):
        message=json.dumps({'error':{'type':'invalid_request_error','code':'NONSECRET-SENTINEL','message':'Invalid tool schema: api_key default=NONSECRET-SENTINEL'}})
        self.events.insert(0,{'type':'error','message':message});code,out=self.run_proof()
        self.assertNotIn('NONSECRET-SENTINEL',json.dumps(out));self.assertEqual(out['toolSchemaLimitMetrics'],[])
    def test_only_exact_numeric_schema_limit_is_recorded(self):
        detail="[StringParam] [tools[0].description] [string_above_max_length] Invalid 'tools[0].description': string too long. Expected a string with maximum length 1048576, but got a string with length 1638746 instead."
        self.events.insert(0,{'type':'error','message':json.dumps({'error':{'type':'invalid_request_error','message':detail}})});code,out=self.run_proof()
        self.assertEqual(out['toolSchemaLimitMetrics'],[{'field':'tool.description','toolIndex':0,'maximumCharacters':1048576,'actualCharacters':1638746}]);self.assertNotIn(detail,json.dumps(out))
