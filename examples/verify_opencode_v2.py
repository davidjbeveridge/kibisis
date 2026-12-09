"""Real standalone V2 skill/MCP/context-resume proof, with bounded private children."""
import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess


def run(start,prompt,session=None):
    command=[str(start),'run','--format','json']
    if session:command+=['--session',session]
    process=subprocess.Popen(command+[prompt],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    try:stdout,stderr=process.communicate(timeout=180)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGTERM)
        try:process.communicate(timeout=10)
        except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.communicate()
        return {'exitCode':None,'timeout':True,'tools':[],'sessionIds':[]},''
    calls=[];ids=set();texts=[];finished=False
    for line in stdout.splitlines():
        try:event=json.loads(line)
        except ValueError:continue
        if event.get('sessionID'):ids.add(event['sessionID'])
        part=event.get('part',{});state=part.get('state',{})
        if event.get('type')=='text':texts.append(part.get('text',''))
        if event.get('type')=='step_finish':finished=True
        if event.get('type')=='tool_use':
            output=str(state.get('output',''))
            calls.append({'tool':part.get('tool'),'status':state.get('status'),'input':state.get('input'),
                          'skillMarker':'Identify dependencies' in output,'mcpResultPresent':'content' in output,
                          'isError':bool(state.get('error')) or '"isError":true' in output.replace(' ','')})
    return {'exitCode':process.returncode,'tools':calls,'sessionIds':sorted(ids),'completed':finished,'stderrPresent':bool(stderr)},'\n'.join(texts)


def verify(setup,out):
    start=Path(setup)/'start';nonce='REGISTRY_V2_'+secrets.token_hex(12)
    skill,_=run(start,'Call only capability_registry_skill_read exactly once with id skill.acceptance-shared. '
                  'Report the first numbered instruction from the actual result, then stop. Remember this harmless context nonce: '+nonce)
    skill_ok=skill.get('exitCode')==0 and skill.get('completed') and len(skill['sessionIds'])==1 and len(skill['tools'])==1 and skill['tools'][0]['tool']=='capability_registry_skill_read' and skill['tools'][0]['input']=={'id':'skill.acceptance-shared'} and skill['tools'][0]['status']=='completed' and skill['tools'][0]['skillMarker'] and not skill['tools'][0]['isError']
    session=skill['sessionIds'][0] if skill_ok else None
    mcp,_=run(start,'Call only capability_registry_upstream_call exactly once with id connector.acceptance-gallium, tool web_status, arguments {}. Report the real status and stop. Use no other tool.',session) if session else ({'tools':[]},'')
    mcp_ok=mcp.get('exitCode')==0 and mcp.get('completed') and mcp['sessionIds']==[session] and len(mcp['tools'])==1 and mcp['tools'][0]['input']=={'id':'connector.acceptance-gallium','tool':'web_status','arguments':{}} and mcp['tools'][0]['tool']=='capability_registry_upstream_call' and mcp['tools'][0]['status']=='completed' and mcp['tools'][0]['mcpResultPresent'] and not mcp['tools'][0]['isError']
    context,text=run(start,'What harmless context nonce did I ask you to remember earlier in this same session? Reply with that nonce only. Use no tools.',session) if session else ({'tools':[]},'')
    resume_ok=context.get('exitCode')==0 and context['sessionIds']==[session] and not context['tools'] and nonce in text
    proof={'verified':bool(skill_ok and mcp_ok and resume_ok),'skillVerified':bool(skill_ok),'mcpReadVerified':bool(mcp_ok),
           'persistedContextResumeVerified':bool(resume_ok),'skill':skill,'mcp':mcp,'resume':context,
           'serverMode':'standalone private server on every CLI invocation','rawOutputPersisted':False}
    proof['entries']=[{'id':'skill.acceptance-shared','kind':'skill','verified':bool(skill_ok)},
                      {'id':'connector.acceptance-gallium','kind':'connector','verified':bool(mcp_ok)}]
    Path(out).write_text(json.dumps(proof,indent=2)+'\n');return proof


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--setup',required=True);p.add_argument('--out',required=True);a=p.parse_args()
    proof=verify(a.setup,a.out);print(json.dumps(proof,indent=2));raise SystemExit(0 if proof['verified'] else 2)
