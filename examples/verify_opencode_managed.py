"""Strict native OpenCode acceptance using a generated tool-only isolated launcher."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess


def verify(setup, out, expected, baseline):
    rows = []
    cases = [
        ('cli.acceptance-head','cli','capability_registry_capability_execute',
         {'id':'cli.acceptance-head','operation':'head','inputs':{}},expected),
        ('skill.acceptance-shared','skill','capability_registry_skill_read',
         {'id':'skill.acceptance-shared'},'Identify dependencies'),
        ('connector.acceptance-gallium','connector','capability_registry_upstream_call',
         {'id':'connector.acceptance-gallium','tool':'web_status','arguments':{}},'content'),
        ('mcp.gallium-status','mcp','capability_registry_upstream_call',
         {'id':'mcp.gallium-status','tool':'web_status','arguments':{}},'content'),
        ('plugin.acceptance-opencode','plugin','registry_receipt',{},'capreg-native-plugin-v1'),
    ]
    for ident, kind, tool, arguments, contains in cases:
        prompt = ('Call only '+tool+' exactly once with arguments '+json.dumps(arguments)+
                  '. Report the actual result briefly. Do not use another tool or perform any other task.')
        row = {'id':ident,'kind':kind,'generated':True,'verified':False}
        try:
            process = subprocess.Popen([str(Path(setup)/'start'),'run','--format','json',prompt],
                                       stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
            try:
                stdout,stderr=process.communicate(timeout=180)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGTERM)
                try: process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid,signal.SIGKILL);process.communicate()
                raise
            completed = subprocess.CompletedProcess(process.args,process.returncode,stdout,stderr)
            calls = []; finished = False
            for line in completed.stdout.splitlines():
                try: event = json.loads(line)
                except ValueError: continue
                if event.get('type') == 'step_finish': finished = True
                if event.get('type') == 'tool_use':
                    part = event.get('part',{}); state = part.get('state',{})
                    output = str(state.get('output',''))
                    matching_input = (state.get('input') == arguments or
                                      (tool == 'registry_receipt' and state.get('input') == {'inputs':'{}'}))
                    ok = (part.get('tool') == tool and matching_input and
                          state.get('status') == 'completed' and not state.get('error') and
                          contains in output and '"isError":true' not in output.replace(' ',''))
                    calls.append({'tool':part.get('tool'),'verified':ok})
            row.update({'exitCode':completed.returncode,'calls':calls,
                        'verified':completed.returncode==0 and finished and len(calls)==1 and calls[0]['verified']})
        except subprocess.TimeoutExpired:
            row['blocker'] = 'local model/native client timed out; raw logs suppressed'
        rows.append(row)
        Path(out).write_text(json.dumps({'client':'opencode','entries':rows,'verified':False},indent=2)+'\n')
    unchanged = all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==value for p,value in baseline.items())
    result = {'client':'opencode','entries':rows,'verified':all(r['verified'] for r in rows) and unchanged,
              'nativeConfigsUnchanged':unchanged,'rawLogsPersisted':False}
    Path(out).write_text(json.dumps(result,indent=2)+'\n')
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--setup',required=True);parser.add_argument('--out',required=True)
    parser.add_argument('--expected',required=True);parser.add_argument('--baseline',required=True);args=parser.parse_args()
    result=verify(args.setup,args.out,args.expected,json.loads(Path(args.baseline).read_text()))
    print(json.dumps(result,indent=2));raise SystemExit(0 if result['verified'] else 2)
