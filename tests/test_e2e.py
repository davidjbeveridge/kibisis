"""Exercise real CLI export, parse preview and use its connection in a subprocess."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT=Path(__file__).resolve().parents[1]

class EndToEnd(unittest.TestCase):
    def test_exported_connection_can_initialize_list_and_call(self):
        with tempfile.TemporaryDirectory() as root:
            out=Path(root)/'preview'
            command=[sys.executable,'-m','capreg','--config','examples/demo.json','export','--client','codex','--profile','demo-codex','--out',str(out)]
            subprocess.run(command,cwd=ROOT,check=True,capture_output=True,text=True)
            cfg=tomllib.loads((out/'codex.preview.toml').read_text())['mcp_servers']['mcp.demo']
            requests=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'capreg-test','version':'1'}}},
                      {'jsonrpc':'2.0','method':'notifications/initialized'},
                      {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                      {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'hello','arguments':{}}}]
            result=subprocess.run([cfg['command'],*cfg['args']],cwd=ROOT,input='\n'.join(map(json.dumps,requests))+'\n',capture_output=True,text=True,check=True,timeout=10)
            responses=[json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual(responses[0]['result']['serverInfo']['name'],'capreg-demo')
            self.assertEqual(responses[1]['result']['tools'][0]['name'],'hello')
            self.assertIn('Hello',responses[2]['result']['content'][0]['text'])

    def test_all_examples_and_paperclip_preview(self):
        commands=[['--config','examples/global.json','--config','examples/example-project.project.json','--config','examples/workstation-b.machine.json','validate'],
                  ['--config','examples/global.json','--config','examples/local.profile.json','route'],
                  ['--config','examples/demo.json','plan','--client','paperclip','--profile','demo-paperclip']]
        for args in commands:
            result=subprocess.run([sys.executable,'-m','capreg',*args],cwd=ROOT,check=True,capture_output=True,text=True)
            self.assertIsInstance(json.loads(result.stdout),dict)
        result=subprocess.run([sys.executable,'-m','capreg','--config','examples/global.json','--config','examples/example-project.project.json','route','--project','example-project'],cwd=ROOT,capture_output=True,text=True)
        self.assertEqual(result.returncode,2)

if __name__=='__main__': unittest.main()
