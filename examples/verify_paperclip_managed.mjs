// Bounded test-agent acceptance through an existing approved Paperclip MCP wrapper.
// Never reads the wrapper's authentication. All raw logs stay in memory.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
const [sdk, wrapper, requestPath, out] = process.argv.slice(2);
if (fs.existsSync(out)) throw new Error('Existing receipt: inspect outcome before retrying');
const load = f => import(pathToFileURL(path.join(sdk,'dist/esm',f)).href);
const {Client} = await load('client/index.js');
const {StdioClientTransport} = await load('client/stdio.js');
const client = new Client({name:'capreg-machine-approval-acceptance',version:'0.8.0'});
const evidence = {verified:false, createdAgent:false, paused:false, calls:[], rawLogsPersisted:false};
const save = () => fs.writeFileSync(out,JSON.stringify(evidence,null,2)+'\n',{mode:0o600});
let agent, issue, run;
try {
  await client.connect(new StdioClientTransport({command:process.execPath,args:[wrapper],stderr:'pipe'}));
  const api = async (method,p,body) => {
    const result = await client.callTool({name:'paperclipApiRequest',arguments:{method,path:p,...(body?{jsonBody:JSON.stringify(body)}:{})}});
    const data = result.structuredContent ?? JSON.parse(result.content.find(c=>c.type==='text').text);
    if(result.isError || (data?.error && !data.id)) {
      evidence.failedAction={method,path:p,status:data?.status??null,errorCode:typeof data?.error==='object'?data.error.code:null};save();
      throw new Error('Paperclip rejected requested API action');
    }
    return data;
  };
  const req = JSON.parse(fs.readFileSync(requestPath,'utf8'));
  const agents = await api('GET',`/companies/${req.companyId}/agents`);
  const chief = agents.find(a=>!a.reportsTo && a.status!=='terminated');
  if(!chief) throw new Error('Existing reporting chain unavailable');
  if(req.existingAgentId){
    const prior=JSON.parse(fs.readFileSync(req.priorProof,'utf8'));
    if(prior.agentId!==req.existingAgentId || !prior.paused)throw new Error('Prior isolated-agent receipt required');
    agent=await api('GET',`/agents/${req.existingAgentId}`);
    if(agent.adapterType!=='opencode_local' || agent.adapterConfig?.command!==req.agent.adapterConfig.command)
      throw new Error('Only this generated isolated test adapter may be resumed');
    await api('POST',`/agents/${agent.id}/resume`,{});evidence.resumedExistingTestAgent=true;
  }else{
    agent = await api('POST',`/companies/${req.companyId}/agents`,{...req.agent,reportsTo:chief.id});
    evidence.createdAgent=true;
  }
  evidence.agentId=agent.id;save();
  try {
    issue=await api('POST',`/companies/${req.companyId}/issues`,{
      title:'Verify newly approved registry entries without profile edits',description:req.prompt,
      status:'todo',priority:'low',assigneeAgentId:agent.id});
    evidence.issueId=issue.id; save();
    for(let n=0;n<12;n++) {
      run=await api('GET',`/issues/${issue.id}/active-run`);
      if(run?.id) break;
      const runs=await api('GET',`/companies/${req.companyId}/heartbeat-runs?agentId=${agent.id}&limit=10`);
      run=runs.find(r=>r.contextSnapshot?.issueId===issue.id);
      if(run?.id) break;
      await new Promise(r=>setTimeout(r,1000));
    }
    if(!run?.id) throw new Error('Assignment did not produce a run; no duplicate invocation sent');
    evidence.runId=run.id;save();
    for(let n=0;n<150;n++) {
      run=await api('GET',`/heartbeat-runs/${run.id}`);
      if(!['queued','running'].includes(run.status))break;
      await new Promise(r=>setTimeout(r,2000));
    }
    evidence.runStatus=run.status; evidence.exitCode=run.exitCode;
    const log=await api('GET',`/heartbeat-runs/${run.id}/log?offset=0&limitBytes=1000000`);
    const events=[];
    const collect = line => {try {const e=JSON.parse(line);if(e.chunk) for(const inner of e.chunk.split('\n')) collect(inner);else events.push(e);}catch{}};
    for(const line of String(log.content??log.text??log.data??'').split('\n'))collect(line);
    const tools=events.filter(e=>e.type==='tool_use').map(e=>({tool:e.part?.tool,...e.part?.state}));
    evidence.calls=req.expected.map(want=>{
      const t=tools.find(t=>t.tool===want.tool && JSON.stringify(t.input)===JSON.stringify(want.input));
      const output=String(t?.output??'');
      return {tool:want.tool,input:want.input,verified:t?.status==='completed' && !t?.error && output.includes(want.contains) && !output.replaceAll(' ','').includes('"isError":true')};
    });
    evidence.unexpectedTools=tools.filter(t=>!req.expected.some(w=>w.tool===t.tool && JSON.stringify(w.input)===JSON.stringify(t.input))).map(t=>t.tool);
    evidence.exactCallCount=tools.length===req.expected.length && req.expected.every(w=>tools.filter(t=>t.tool===w.tool && JSON.stringify(t.input)===JSON.stringify(w.input)).length===1);
    evidence.verified=run.status==='succeeded' && evidence.calls.every(c=>c.verified) && !evidence.unexpectedTools.length && evidence.exactCallCount;
  } finally {
    try {
      if(run?.id) {const current=await api('GET',`/heartbeat-runs/${run.id}`);if(['queued','running'].includes(current.status)){await api('POST',`/heartbeat-runs/${run.id}/cancel`,{});evidence.cancelled=true;}}
      if(issue?.id) await api('PATCH',`/issues/${issue.id}`,{status:'done',description:'Bounded registry acceptance finished; verified='+evidence.verified+'. Test agent paused. Sanitized proof is retained locally.'});
    } finally {
      const paused=await api('POST',`/agents/${agent.id}/pause`,{});evidence.paused=paused.status==='paused';save();
    }
  }
} catch {evidence.blocker='Paperclip acceptance failed; inspect isolated test run, not production configs';save();}
finally {await client.close();}
console.log(JSON.stringify(evidence));process.exitCode=evidence.verified&&evidence.paused?0:2;
