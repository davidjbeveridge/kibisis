"""Strict read-only model proof in an already-prepared independent testbed."""
import argparse,hashlib,json,os,subprocess
from pathlib import Path

def matching_output(result,expected):
    values=[]
    if isinstance(result.get('structuredContent'),dict):values.append(result['structuredContent'])
    for item in result.get('content',[]):
        if item.get('type')=='text':
            try:values.append(json.loads(item.get('text','')))
            except ValueError:pass
    return not result.get('isError',False) and any(isinstance(v,dict) and v.get('exitCode')==0 and v.get('executed') is True and v.get('stdout','').strip()==expected for v in values)

def main():
    p=argparse.ArgumentParser();p.add_argument('--home',required=True);p.add_argument('--profile');p.add_argument('--gallium',action='store_true');p.add_argument('--codex',default='/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex');a=p.parse_args()
    home=Path(a.home).expanduser().resolve();native=Path.home()/'.codex/config.toml';before=native.read_bytes()
    if home==native.parent or native.parent in home.parents:raise ValueError('Not an isolated home')
    expected=subprocess.check_output(['git','rev-parse','HEAD'],cwd=Path.home()/'.local/share/capability-registry/peer-config',text=True).strip()
    prompt='Call capability_registry capability_execute exactly once with id cli.registry-peer, operation head, inputs {}. '
    if a.gallium:prompt+='Also call gallium web_status once with {}. '
    prompt+='Do not call shell, files, browser, web, or any other operation. Report the result.'
    cmd=[a.codex,'exec','--ephemeral','--skip-git-repo-check','--json']
    if a.profile:cmd+=['--profile',a.profile]
    env=os.environ.copy();env['CODEX_HOME']=str(home)
    r=subprocess.run(cmd+[prompt],cwd=home/'workspace',env=env,capture_output=True,text=True,timeout=240)
    registry=False;gallium=False;calls=[];unexpected=[];warnings=0;completed=False
    for line in r.stdout.splitlines():
        try:e=json.loads(line)
        except ValueError:continue
        if e.get('type')=='turn.completed':completed=True
        if e.get('type')!='item.completed':continue
        i=e.get('item',{});kind=i.get('type')
        if kind=='error':warnings+=1
        elif kind=='mcp_tool_call':
            result=i.get('result') or {};ok=i.get('status')=='completed' and i.get('error') is None and not result.get('isError',False)
            if i.get('server')=='capability_registry' and i.get('tool')=='capability_execute' and i.get('arguments')=={'id':'cli.registry-peer','operation':'head','inputs':{}}:
                registry=ok and matching_output(result,expected);calls.append('registry.head')
            elif a.gallium and i.get('server')=='gallium' and i.get('tool')=='web_status' and i.get('arguments')=={}:
                gallium=ok and bool(result.get('content') or result.get('structuredContent'));calls.append('gallium.web_status')
            else:unexpected.append('unrequested MCP call')
        elif kind not in ['reasoning','agent_message']:unexpected.append('unclassified client item')
    unchanged=native.read_bytes()==before
    verified=r.returncode==0 and completed and registry and (gallium if a.gallium else True) and not unexpected and len(calls)==(2 if a.gallium else 1) and unchanged
    out={'verified':verified,'exitCode':r.returncode,'registryVerified':registry,'galliumVerified':gallium,'expectedCommit':expected,'calls':calls,'unexpected':unexpected,'startupWarnings':warnings,'nativeConfigUnchanged':unchanged,'nativeConfigSha256':hashlib.sha256(before).hexdigest(),'rawOutput':'not persisted'}
    dest=home/('native-mcps-proof.json' if a.profile else 'current-client-proof.json');dest.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(out,indent=2));return 0 if verified else 2
if __name__=='__main__':raise SystemExit(main())
