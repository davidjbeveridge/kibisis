// Real SDK entry-point proof; operator-only fixture actions are never MCP tools.
import fs from 'node:fs';import path from 'node:path';import {pathToFileURL} from 'node:url';import {execFileSync} from 'node:child_process';
const [sdk,python,repo,requestFile,out]=process.argv.slice(2);
if(fs.existsSync(out))throw new Error('Existing proof: inspect before retry');
const req=JSON.parse(fs.readFileSync(requestFile,'utf8'));
const load=f=>import(pathToFileURL(path.join(sdk,'dist/esm',f)).href);
const {Client}=await load('client/index.js');const {StdioClientTransport}=await load('client/stdio.js');
const env={PATH:process.env.PATH,HOME:process.env.HOME,PYTHONDONTWRITEBYTECODE:'1',CAPREG_MACHINE_STATE:req.state};
if(req.queue)env.CAPREG_PROPOSAL_DIR=req.queue;
const c=new Client({name:'capreg-management-qualification',version:'0.13.0'});
const proof={verified:false,modelPrompts:0,operatorWritesViaMcp:false,rawLogsExported:false};
const cli=(...args)=>JSON.parse(execFileSync(python,['-m','capreg',...req.configs.flatMap(p=>['--config',p]),...args],{cwd:repo,env,encoding:'utf8',stdio:['pipe','pipe','pipe']}));
try{
 await c.connect(new StdioClientTransport({command:process.execPath,args:[path.join(repo,'capreg/mcp_server.mjs'),sdk,python,req.profile,...req.configs],env,stderr:'pipe'}));
 const tools=await c.listTools();proof.catalogToolsAdvertised=['catalog_search','catalog_describe'].every(n=>tools.tools.some(t=>t.name===n));
 proof.applyInstallActivateAbsent=!tools.tools.some(t=>/^(local_activate|install_fixture|reconcile_apply|harness_apply)$/.test(t.name));
 const listing=await c.callTool({name:'catalog_search',arguments:{query:'Synthetic'}});
 const row=listing.structuredContent?.entries.find(x=>x.id===req.id);
 proof.uninstalledSetupVisible=Boolean(row?.setup?.steps?.length)&&row.callable===false;
 proof.privateBindingsNotAdvertised=!JSON.stringify(listing).includes('127.0.0.1')&&!JSON.stringify(listing).includes('secretRefs');
 const blocked=await c.callTool({name:'upstream_call',arguments:{id:req.id,tool:'fixture_read',arguments:{}}});
 proof.unapprovedInvocationBlocked=blocked.isError===true;
 if(req.mode==='peer'){
  proof.verified=proof.catalogToolsAdvertised&&proof.applyInstallActivateAbsent&&proof.uninstalledSetupVisible&&proof.privateBindingsNotAdvertised&&proof.unapprovedInvocationBlocked;
 }else{
  try {
    const bad=await c.callTool({name:'catalog_propose',arguments:{id:'mcp.bad',entry:{kind:'mcp',title:'Bad',command:'/usr/bin/true'}}});
    proof.executableProposalBlocked=bad.isError===true;
  } catch {proof.executableProposalBlocked=true;}
  const staged=await c.callTool({name:'catalog_propose',arguments:{id:'mcp.proposed',entry:{kind:'mcp',title:'Synthetic proposed setup',portability:'portable',setup:{vendor:'Fixture',steps:['manual-vendor-setup']}}}});
  proof.metadataProposalStaged=!staged.isError&&staged.structuredContent?.status==='staged-for-review';
  cli('local-activate','--state',req.state,'--id',req.id,'--url',req.url,'--contract',req.contract,'--expected-contract-sha256',req.contractSha256,'--expected-sha256',req.entrySha256,'--owner','SDK fixture operator','--client',req.harness,'--artifact',req.artifact);
  const active=await c.callTool({name:'upstream_call',arguments:{id:req.id,tool:'fixture_read',arguments:{}}});
  proof.reviewedActivationPickedUp=!active.isError&&JSON.stringify(active).includes('CAPREG_LOCAL_FIXTURE_OK');
  cli('machine-revoke','--state',req.state,'--id',req.id);
  proof.revocationPickedUp=(await c.callTool({name:'upstream_call',arguments:{id:req.id,tool:'fixture_read',arguments:{}}})).isError===true;
  proof.verified=['catalogToolsAdvertised','applyInstallActivateAbsent','uninstalledSetupVisible','privateBindingsNotAdvertised','unapprovedInvocationBlocked','executableProposalBlocked','metadataProposalStaged','reviewedActivationPickedUp','revocationPickedUp'].every(k=>proof[k]);
 }
}catch{proof.blocker='Bounded fixture SDK management proof failed; diagnostics suppressed'}
finally{await c.close();fs.writeFileSync(out,JSON.stringify(proof,null,2)+'\n',{mode:0o600})}
console.log(JSON.stringify(proof));process.exitCode=proof.verified?0:2;
