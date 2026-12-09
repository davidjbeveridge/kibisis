"""Live saved-configuration check. Never persist native logs or arbitrary tool data."""
import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tomllib
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from capreg.core import canonical
from capreg.codexinstall import digest,toml_value


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--model");parser.add_argument("--codex",default="codex");parser.add_argument("--invocation-entry",action="store_true");parser.add_argument("--enable-feature",action="append",default=[],choices=["code_mode","code_mode_only","code_mode_tool_search"]);parser.add_argument("--disable-feature",action="append",default=[],choices=["code_mode","code_mode_only","code_mode_tool_search"]);parser.add_argument("--prefer-homebrew-node",action="store_true");parser.add_argument("--native-server",required=True);parser.add_argument("--native-tool",required=True);parser.add_argument("--native-arguments",default="{}");parser.add_argument("--sdk-root");parser.add_argument("--node");parser.add_argument("--registry-config");parser.add_argument("--registry-profile");parser.add_argument("--peer-directory");options=parser.parse_args()
    home=Path.home();native=home/'.codex/config.toml';before=native.read_bytes();d=tomllib.loads(before.decode())
    if not options.invocation_entry and 'capability_registry' not in d.get('mcp_servers',{}):raise SystemExit('Saved registry entry absent; installation not verified')
    expected=subprocess.check_output(['git','rev-parse','HEAD'],cwd=Path(options.peer_directory).expanduser() if options.peer_directory else home/'.local/share/capability-registry/peer-config',text=True).strip()
    native_args=json.loads(options.native_arguments)
    prompt=('This is a bounded verification of the saved Codex configuration. '
            'Call capability_registry.capability_execute exactly with id "cli.registry-peer", operation "head", inputs {}. '
            f'Also call the existing native {options.native_server} MCP {options.native_tool} tool with {json.dumps(native_args)}. These are read-only. '
            'Use tool discovery if necessary, but do not invoke shell, browser, files, web search, credentials, plugins, or any other operation. '
            'Then report the actual registry commit and whether the native status returned. Do not repeat tools.')
    command=[options.codex,'exec','--ephemeral','--skip-git-repo-check','--json','--sandbox','read-only',prompt]
    if options.model:command[2:2]=['--model',options.model]
    for feature in options.enable_feature:command[2:2]=['--enable',feature]
    for feature in options.disable_feature:command[2:2]=['--disable',feature]
    if options.invocation_entry:
        from capreg.codexinstall import server_entry
        if not all((options.sdk_root,options.registry_config,options.registry_profile)):
            parser.error('--invocation-entry requires --sdk-root, --registry-config and --registry-profile')
        sdk=Path(options.sdk_root).expanduser()
        node=options.node or shutil.which('node')
        if not node:
            parser.error('provide a reviewed Node executable')
        entry=server_entry([Path(options.registry_config).expanduser()],options.registry_profile,sdk,node,sys.executable)
        command[2:2]=['-c','mcp_servers.capability_registry='+toml_value(entry)]
    environment=os.environ.copy()
    if options.prefer_homebrew_node:environment['PATH']='/opt/homebrew/bin:'+environment.get('PATH','')
    try:r=subprocess.run(command,cwd=ROOT,env=environment,capture_output=True,text=True,timeout=240)
    except subprocess.TimeoutExpired:
        out={'verified':False,'timedOut':True,'rawOutput':'suppressed','configUnchanged':native.read_bytes()==before}
    else:
        calls=[];completed=False;registry=False;native_ok=False;unexpected=0;unexpected_items=[];startup_warnings=0;failed=[];failure_codes=[];failure_categories=[];tool_schema_metrics=[]
        for line in r.stdout.splitlines():
            try:e=json.loads(line)
            except ValueError:continue
            if e.get('type')=='turn.completed':completed=True
            if e.get('type')=='error':
                message=e.get('message','')
                try:
                    payload=json.loads(message);err=payload.get('error',{})
                    import re
                    if isinstance(err,dict):
                        for key in ('type','code'):
                            value=err.get(key)
                            if value in ('invalid_request_error','model_not_found','rate_limit_exceeded','insufficient_quota','server_error','authentication_error','invalid_api_key'):failure_codes.append(value)
                        detail=err.get('message','')
                        if isinstance(detail,str):
                            match=re.fullmatch(r"\[StringParam\] \[tools\[(\d+)\]\.description\] \[string_above_max_length\] Invalid 'tools\[\1\]\.description': string too long\. Expected a string with maximum length (\d+), but got a string with length (\d+) instead\.",detail)
                            if match:tool_schema_metrics.append({'field':'tool.description','toolIndex':int(match[1]),'maximumCharacters':int(match[2]),'actualCharacters':int(match[3])})
                except (ValueError,TypeError):pass
                for term in ('not supported','model','tool','service_tier','authentication','unauthorized','quota','rate limit','web_search','invalid'):
                    if term in str(message).lower():failure_categories.append(term)
            i=e.get('item',{})
            if e.get('type')=='item.completed' and i.get('type')=='error':startup_warnings+=1
            if e.get('type')=='item.completed' and i.get('type')=='mcp_tool_call':
                server=i.get('server');tool=i.get('tool');args=i.get('arguments');result=i.get('result') or {}
                ok=i.get('status')=='completed' and i.get('error') is None and not result.get('isError',False)
                known=(server=='capability_registry' and tool=='capability_execute' and args=={'id':'cli.registry-peer','operation':'head','inputs':{}}) or (server==options.native_server and tool==options.native_tool and args==native_args)
                if known:
                    calls.append({'server':server,'tool':tool,'arguments':args,'status':i.get('status'),'succeeded':ok})
                    if server=='capability_registry':
                        contents=[]
                        if isinstance(result.get('structuredContent'),dict):contents.append(result['structuredContent'])
                        for c in result.get('content',[]):
                            if c.get('type')=='text':
                                try:contents.append(json.loads(c.get('text','')))
                                except ValueError:pass
                        registry=registry or (ok and any(v.get('exitCode')==0 and v.get('stdout','').strip()==expected for v in contents if isinstance(v,dict)))
                    else:native_ok=native_ok or (ok and bool(result.get('content') or result.get('structuredContent')))
                else:
                    unexpected+=1;unexpected_items.append({'type':'unrequested MCP operation'})
            elif e.get('type')=='item.completed' and i.get('type') not in ('reasoning','agent_message','error'):
                unexpected+=1;unexpected_items.append({'type':i.get('type') if i.get('type') in ('command_execution','web_search','file_change','code_execution','function_call','dynamic_tool_call','tool_search') else 'unrecognized client item'})
            elif e.get('type')=='turn.failed':failed.append('turn.failed')
        out={'verified':r.returncode==0 and completed and registry and native_ok and not unexpected and native.read_bytes()==before,
             'toolSchemaLimitMetrics':tool_schema_metrics,'failureCodes':sorted(set(failure_codes)),'failureCategories':sorted(set(failure_categories)),
             'exitCode':r.returncode,'turnCompleted':completed,'registryOperationVerified':registry,'nativeConnectionVerified':native_ok,
             'matchingCalls':calls,'unexpectedCalls':unexpected,'unexpectedItemSummaries':unexpected_items,'nativeStartupWarnings':startup_warnings,'expectedCommit':expected,'configUnchanged':native.read_bytes()==before,
             'nativeConfigSha256':digest(before),'rawOutput':'suppressed; never persisted','inferenceOverrides':bool(options.model),'savedDefaultsChanged':native.read_bytes()!=before,'authStoresReadByVerifier':False,'nativeClientUsesOwnAuthentication':True,'nativeAuthSessionTokensCopied':False}
    out['nodeRuntimePreference']='/opt/homebrew/bin/node via invocation PATH' if options.prefer_homebrew_node else None
    out['toolPresentationOverrides']={'enabled':options.enable_feature,'disabled':options.disable_feature};out['nativeVerificationTarget']={'server':options.native_server,'tool':options.native_tool,'arguments':native_args}
    out['codexExecutable']=options.codex;out['modelOverride']=options.model;out['entrySource']='invocation' if options.invocation_entry else 'saved native configuration';out['savedDefaultModel']=d.get('model')
    target='invocation-codex-proof.json' if options.invocation_entry else 'saved-codex-proof.json'
    (ROOT/'local'/target).write_text(canonical(out));print(canonical(out));return 0 if out['verified'] else 2
if __name__=='__main__':raise SystemExit(main())
