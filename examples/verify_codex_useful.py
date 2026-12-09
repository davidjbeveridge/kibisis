import json,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from capreg.core import load,resolve,canonical
from capreg.clients import codex_local_args
config=ROOT/'local/native-client.json';sdk=Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
doc=resolve([load(config)]);from capreg.runtime import codex_command
command=codex_command([config],'codex',sdk)
args=command[2:]
expected=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
prompt='Call only capability_registry.capability_execute with id cli.git, operation head, inputs {}. Return the full actual commit hash from the result. Do not use shell or other tools.'
r=subprocess.run(command+[prompt],cwd=ROOT,capture_output=True,text=True,timeout=180)
calls=[]
for line in r.stdout.splitlines():
 try:e=json.loads(line)
 except ValueError:continue
 i=e.get('item',{})
 if i.get('type')=='mcp_tool_call':calls.append({k:i.get(k) for k in ('server','tool','arguments','status','result','error')})
verified=r.returncode==0 and any(i['server']=='capability_registry' and i['tool']=='capability_execute' and i['arguments']=={'id':'cli.git','operation':'head','inputs':{}} and i['status']=='completed' and not i['error'] and not (i['result'] or {}).get('isError') and expected in json.dumps(i['result']) for i in calls)
out={'client':'codex','exitCode':r.returncode,'calls':calls,'verified':verified,'expectedCommit':expected,'route':'route.native','configWrites':False}
(ROOT/'local/codex-useful-proof.json').write_text(canonical(out));print(canonical({'verified':verified,'exitCode':r.returncode,'calls':len(calls)}))
raise SystemExit(0 if verified else 2)
