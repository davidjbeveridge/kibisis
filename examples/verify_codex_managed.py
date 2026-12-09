"""Native model proof against an explicitly selected independent Codex login home."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from capreg.managed import local_path
from capreg.runtime import codex_command


def values(result):
    found=[]
    for field in ('structuredContent','structured_content'):
        if isinstance(result.get(field),dict):found.append(result[field])
    for part in result.get('content',[]):
        if part.get('type')=='text':
            try: found.append(json.loads(part.get('text','')))
            except ValueError:pass
    return found


def verify(setup, home, baseline, out, model):
    setup=local_path(setup);home=local_path(home);m=json.loads((setup/'manifest.json').read_text())
    if m['client']!='codex' or not (home/'workspace').is_dir():raise ValueError('Prepared independent Codex home required')
    os.environ['CAPREG_MACHINE_STATE']=m['ledger'];os.environ['CAPREG_READ_ONLY_CEILING']='1';os.environ['CODEX_HOME']=str(home)
    command=codex_command(m['configs'],m['profile'],m['sdk'],codex=m['executable'],model=model)
    command+=['--sandbox','read-only','-c','web_search="disabled"']
    wanted={'capability_execute':{'id':'cli.acceptance-head','operation':'head','inputs':{}},
            'skill_read':{'id':'skill.acceptance-shared'},
            'upstream_call':{'id':'connector.acceptance-gallium','tool':'web_status','arguments':{}}}
    expected=subprocess.check_output(['git','rev-parse','HEAD'],cwd=m['root'],text=True).strip()
    prompt=('Call only these registry MCP reads exactly once each: capability_execute id cli.acceptance-head operation head inputs {}; '
            'skill_read id skill.acceptance-shared; upstream_call id connector.acceptance-gallium tool web_status arguments {}. '
            'Use no shell, browser, file, web, or other tool. Report actual results.')
    proof={'client':'codex','calls':[],'verified':False,'independentHome':True,'rawLogsPersisted':False,
           'inferenceSelection':'explicit existing native subscription; no registry-route fallback'}
    try:
        result=subprocess.run(command+[prompt],cwd=home/'workspace',capture_output=True,text=True,timeout=180)
        completed=False;unexpected=[]
        for line in result.stdout.splitlines():
            try:event=json.loads(line)
            except ValueError:continue
            if event.get('type')=='turn.completed':completed=True
            if event.get('type')!='item.completed':continue
            item=event.get('item',{});kind=item.get('type');tool=item.get('tool');payload=item.get('result') or {}
            if kind=='mcp_tool_call':
                data=values(payload)
                ok=(item.get('server')=='capability_registry' and tool in wanted and item.get('arguments')==wanted[tool]
                    and item.get('status')=='completed' and not item.get('error') and not payload.get('isError')
                    and not payload.get('is_error') and not any(isinstance(v,dict) and v.get('isError') for v in data))
                if tool=='capability_execute':ok=ok and any(isinstance(v,dict) and v.get('executed') is True and v.get('exitCode')==0 and v.get('stdout','').strip()==expected for v in data)
                if tool=='skill_read':ok=ok and any(isinstance(v,dict) and 'Identify dependencies' in v.get('body','') and v.get('sha256') for v in data)
                if tool=='upstream_call':ok=ok and any(isinstance(v,dict) and (v.get('content') or v.get('structuredContent')) for v in data)
                proof['calls'].append({'tool':tool,'arguments':item.get('arguments'),'verified':bool(ok)})
            elif kind not in ('reasoning','agent_message'):unexpected.append(kind)
        unchanged=all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==v for p,v in baseline.items())
        proof.update({'exitCode':result.returncode,'turnCompleted':completed,'unexpectedItemKinds':unexpected,'nativeConfigsUnchanged':unchanged})
        proof['verified']=(result.returncode==0 and completed and len(proof['calls'])==3 and all(c['verified'] for c in proof['calls']) and not unexpected and unchanged)
    except subprocess.TimeoutExpired:proof['blocker']='Independent Codex client timed out; raw diagnostics suppressed'
    Path(out).write_text(json.dumps(proof,indent=2)+'\n');return proof


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--setup',required=True);p.add_argument('--home',required=True)
    p.add_argument('--baseline',required=True);p.add_argument('--out',required=True);p.add_argument('--model',help='Retired: configure inference in the selected home')
    p.add_argument('--native-subscription',action='store_true',required=True);a=p.parse_args()
    proof=verify(a.setup,a.home,json.loads(Path(a.baseline).read_text()),a.out,a.model)
    print(json.dumps(proof,indent=2));raise SystemExit(0 if proof['verified'] else 2)
