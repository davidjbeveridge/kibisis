// Prove approval, revocation and skill-update propagation in one live MCP session.
// Fixture paths and installed-script review are supplied explicitly; no remote code.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {execFileSync} from 'node:child_process';
const [sdk, python, repo, registry, ledger, skillFile, out] = process.argv.slice(2);
const load = f=>import(pathToFileURL(path.join(sdk,'dist/esm',f)).href);
const {Client}=await load('client/index.js');const {StdioClientTransport}=await load('client/stdio.js');
const c=new Client({name:'registry-live-approval-reload',version:'0.8.0'});
const env={...process.env,CAPREG_MACHINE_STATE:ledger,CAPREG_READ_ONLY_CEILING:'1'};
const cli=(...args)=>JSON.parse(execFileSync(python,['-m','capreg','--config',registry,...args],{cwd:repo,env,encoding:'utf8'}));
const id='skill.acceptance-live';
const beforeProfiles=JSON.stringify(JSON.parse(fs.readFileSync(registry,'utf8')).profiles);
const hash=cli('machine-status','--state',ledger,'--client','codex').entries.find(x=>x.id===id).entrySha256;
const approve=()=>cli('machine-approve','--state',ledger,'--id',id,'--client','codex','--client','paperclip','--client','opencode','--owner','Kibisis Maintainer (isolated update test)','--expected-sha256',hash);
const read=()=>c.callTool({name:'skill_read',arguments:{id}});
const evidence={singleConnection:true,verified:false};
try{
 await c.connect(new StdioClientTransport({command:process.execPath,args:[path.join(repo,'capreg/mcp_server.mjs'),sdk,python,'acceptance-codex',registry],env,stderr:'pipe'}));
 evidence.unapprovedBlocked=(await read()).isError===true;
 approve(); const first=await read();evidence.newApprovalPickedUp=!first.isError&&JSON.stringify(first).includes('REGISTRY_REVISION_ONE');
 fs.writeFileSync(skillFile,'---\nname: registry-live-reload\ndescription: Harmless isolated update receipt.\n---\nREGISTRY_REVISION_TWO\n');
 evidence.changedBytesBlocked=(await read()).isError===true;
 approve();const second=await read();evidence.reviewedUpdatePickedUp=!second.isError&&JSON.stringify(second).includes('REGISTRY_REVISION_TWO');
 cli('machine-revoke','--state',ledger,'--id',id);evidence.revocationPickedUp=(await read()).isError===true;
 evidence.profileExposureListUnchanged=beforeProfiles===JSON.stringify(JSON.parse(fs.readFileSync(registry,'utf8')).profiles);
 evidence.verified=['unapprovedBlocked','newApprovalPickedUp','changedBytesBlocked','reviewedUpdatePickedUp','revocationPickedUp','profileExposureListUnchanged'].every(k=>evidence[k]);
}finally{await c.close();fs.writeFileSync(out,JSON.stringify(evidence,null,2)+'\n');}
console.log(JSON.stringify(evidence));process.exitCode=evidence.verified?0:2;
