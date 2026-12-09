// Use the existing user's MCP wrapper. It owns auth; this program never reads tokens.
import fs from 'node:fs';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
const [sdk,wrapper,requestPath,outPath]=process.argv.slice(2);
const load=async file=>import(pathToFileURL(path.join(sdk,'dist/esm',file)).href);
const {Client}=await load('client/index.js'),{StdioClientTransport}=await load('client/stdio.js');
const client=new Client({name:'capreg-live-paperclip-verification',version:'0.4.0'});
let agentId,runId;const evidence={client:'paperclip',createdAgent:false,paused:false,verified:false};
const save=()=>fs.writeFileSync(outPath,JSON.stringify(evidence,null,2)+'\n');
try {
 await client.connect(new StdioClientTransport({command:process.execPath,args:[wrapper],stderr:'pipe'}));
 const api=async(method,p,body)=>{
  const result=await client.callTool({name:'paperclipApiRequest',arguments:{method,path:p,...(body?{jsonBody:JSON.stringify(body)}:{})}});
  const data=result.structuredContent??JSON.parse(result.content.find(c=>c.type==='text').text);
  if(result.isError || (data?.error && !data.id))throw new Error('Paperclip API rejected '+method+' '+p+' status '+(data.status??'unknown'));
  return data;
 };
 const req=JSON.parse(fs.readFileSync(requestPath,'utf8'));
 const agents=await api('GET',`/companies/${req.companyId}/agents`);
 const chief=agents.find(a=>a.reportsTo===null&&a.status!=='terminated');
 if(!chief)throw new Error('No existing chief reporting chain found');
 req.agent.reportsTo=chief.id;
 let created;
 if(req.existingAgentId){created=await api('PATCH',`/agents/${req.existingAgentId}`,{adapterConfig:req.agent.adapterConfig,replaceAdapterConfig:true});await api('POST',`/agents/${req.existingAgentId}/resume`,{});}
 else created=await api('POST',`/companies/${req.companyId}/agents`,req.agent);
 agentId=created.id;evidence.agentId=agentId;evidence.createdAgent=!req.existingAgentId;save();
 try {
  const startedAt=Date.now();
  if(!req.issueId){const issue=await api('POST',`/companies/${req.companyId}/issues`,{title:'Verify capability registry Git operation',description:'This is a bounded integration verification. Call capability_registry.capability_execute with id cli.git, operation head, inputs {} and report the full Git commit hash. Do not run tests, shell, browse, or delegate. The coordinator will record the result and disposition externally after this heartbeat.',status:'todo',priority:'low',assigneeAgentId:agentId});req.issueId=issue.id;evidence.issueId=issue.id;save();}
  evidence.issueId=req.issueId;
  if(req.issueId && !evidence.createdAgent) await api('PATCH',`/issues/${req.issueId}`,{status:'todo',description:'Call only capability_registry.capability_execute with id cli.git, operation head, inputs {}. Return the full actual hash. Do not run shell, tests, browser or delegate. Coordinator records disposition.'});
  let run=await api('GET',`/issues/${req.issueId}/active-run`);
  if(!run) run=await api('POST',`/agents/${agentId}/heartbeat/invoke`,{payload:{issueId:req.issueId},reason:'bounded-capability-registry-integration',idempotencyKey:'capreg-useful-v04-'+agentId+'-'+req.issueId+'-'+Date.now(),forceFreshSession:true});
  if(!run?.id){const runs=await api('GET',`/companies/${req.companyId}/heartbeat-runs?agentId=${agentId}&limit=10`);run=runs.find(r=>r.contextSnapshot?.issueId===req.issueId && Date.parse(r.createdAt)>=startedAt-1000);}
  runId=run?.id;evidence.runId=runId;save();
  if(!runId)throw new Error('Heartbeat skipped');
  let status;
  for(let i=0;i<60;i++){
   status=await api('GET',`/heartbeat-runs/${runId}`);
   if(!['queued','running'].includes(status.status))break;
   await new Promise(r=>setTimeout(r,2000));
  }
  evidence.status=status.status;evidence.exitCode=status.exitCode;evidence.errorCode=status.errorCode;
  const log=await api('GET',`/heartbeat-runs/${runId}/log?offset=0&limitBytes=200000`);
  // Log envelope is filtered down to successful registry call evidence only.
  const raw=log.content??log.text??log.data??'';let calls=[];
  for(const line of String(raw).split('\n')){
   try{
    const envelope=JSON.parse(line);let e=envelope;
    if(envelope.chunk){for(const inner of envelope.chunk.split('\n')){try{const x=JSON.parse(inner);if(x.item?.type==='mcp_tool_call'&&x.type==='item.completed')calls.push(x.item);}catch{}}}
    if(e.item?.type==='mcp_tool_call'&&e.type==='item.completed')calls.push(e.item);
   }catch{}
  }
  evidence.logEnvelopeKeys=Object.keys(log);
  evidence.calls=calls.map(c=>({server:c.server,tool:c.tool,arguments:c.arguments,status:c.status,result:c.result}));
  evidence.verified=status.status==='succeeded'&&calls.some(c=>c.tool==='capability_execute'&&c.server==='capability_registry'&&c.status==='completed'&&!c.error&&!c.result?.isError&&JSON.stringify(c.arguments)===JSON.stringify({id:'cli.git',operation:'head',inputs:{}})&&JSON.stringify(c.result).includes(req.expectedCommit));
 } finally {
  try {
   if(runId){const state=await api('GET',`/heartbeat-runs/${runId}`);if(['queued','running'].includes(state.status)){await api('POST',`/heartbeat-runs/${runId}/cancel`,{});evidence.cancelledUnfinishedRun=true;}}
  } catch(error){evidence.cleanupDiagnostic=error.message;}
  try {
   if(evidence.issueId) await api('PATCH',`/issues/${evidence.issueId}`,{status:'done',description:'Bounded registry check executed. Verified successful exact registry tool result: '+evidence.verified+'. Evidence retained in capability registry; test agent paused.'});
  } finally {
   const paused=await api('POST',`/agents/${agentId}/pause`,{});evidence.paused=paused.status==='paused';save();
  }
 }

} catch(error){evidence.blocker=error.message;save();}
finally{await client.close();}
console.log(JSON.stringify(evidence));process.exitCode=evidence.verified&&evidence.paused?0:2;
