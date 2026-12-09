"""Real OpenCode positive/negative proof; only allowlisted evidence is saved."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from capreg.core import load,resolve,canonical
from capreg.clients import opencode_config


def run(executable,config,prompt,pure=True):
    env=os.environ.copy();env['OPENCODE_CONFIG_CONTENT']=json.dumps(config)
    # Keep existing native config/auth ownership. Only invocation overrides are supplied.
    command=[executable,'run','--format','json','--dir',str(ROOT)]
    if pure:command.append('--pure')
    result=subprocess.run(command+[prompt],env=env,capture_output=True,text=True,timeout=240)
    tools=[];texts=[];types=set()
    for line in result.stdout.splitlines():
        try:e=json.loads(line)
        except ValueError:continue
        types.add(e.get('type','unknown'))
        part=e.get('part',{})
        if e.get('type')=='tool_use':
            state=part.get('state',{})
            tools.append({'tool':part.get('tool'),'status':state.get('status'),'input':state.get('input'),
                          'output':state.get('output',''), 'error':state.get('error')})
        elif e.get('type')=='text':texts.append(part.get('text',''))
    return {'exitCode':result.returncode,'types':sorted(types),'tools':tools,'text':'\n'.join(texts),
            'diagnosticsPresent':bool(result.stderr)}


def main():
    p=argparse.ArgumentParser();p.add_argument('--executable',required=True);p.add_argument('--config',required=True);p.add_argument('--sdk-root',required=True);p.add_argument('--out',required=True);a=p.parse_args()
    doc=resolve([load(a.config)]);config=opencode_config(doc,[a.config],'opencode',a.sdk_root,tool_only=True)
    expected=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    prompt='Use only capability_registry_capability_execute with id cli.git and operation head and inputs {}. Return the full actual Git commit hash from that tool. Do not guess or use any other tool.'
    negative_config=json.loads(json.dumps(config));negative_config['mcp']={};negative_config['plugin']=[]
    negative=run(a.executable,negative_config,prompt)
    positive=run(a.executable,config,prompt)
    skill=run(a.executable,config,'Use only capability_registry_skill_read with id skill.speed. State the first numbered instruction from its actual result. Do not use other tools.')
    plugin=run(a.executable,config,'Call registry_receipt and report its receipt string. Do not use other tools.',pure=False)
    def proven(result,fragment,output):
        return result['exitCode']==0 and any(t['tool']==fragment and t['status']=='completed' and not t.get('error') and output in t['output'] and not ('\"isError\":true' in t['output'].replace(' ','')) for t in result['tools'])
    evidence={'client':'opencode','negative':negative,'positive':positive,'skill':skill,'plugin':plugin,
              'positiveVerified':proven(positive,'capability_registry_capability_execute',expected) and any(t['input']=={'id':'cli.git','operation':'head','inputs':{}} for t in positive['tools']),
              'negativeVerified':negative['exitCode']==0 and bool(negative['text']) and 'step_finish' in negative['types'] and any(w in negative['text'].lower() for w in ('no access', 'not have access', "don't have access", 'unavailable', 'cannot execute')) and not any('capability_registry' in str(t['tool']) and t['status']=='completed' for t in negative['tools']) and expected not in negative['text'],
              'skillVerified':proven(skill,'capability_registry_skill_read','Identify dependencies') and any(t['input']=={'id':'skill.speed'} for t in skill['tools']),
              'pluginVerified':proven(plugin,'registry_receipt','capreg-native-plugin-v1'),
              'expectedCommit':expected,'configWrites':False,
              'scope':'Tool-only task invocation, not impossible under unrestricted same-user shell access.'}
    Path(a.out).write_text(canonical(evidence))
    print(canonical({k:v for k,v in evidence.items() if k.endswith('Verified') or k in ('client','expectedCommit')}),end='')
    return 0 if all(evidence[k] for k in ('positiveVerified','negativeVerified','skillVerified','pluginVerified')) else 2
if __name__=='__main__':raise SystemExit(main())
