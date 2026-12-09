// Verify every reviewed library binding through the same MCP adapter clients use.
// This is transport/body verification, not a model invocation for every skill.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {execFileSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';
const [manifestPath,python,out]=process.argv.slice(2);
const m=JSON.parse(fs.readFileSync(manifestPath,'utf8'));
const ledger=JSON.parse(fs.readFileSync(m.ledger,'utf8'));
const env={...process.env,CAPREG_MACHINE_STATE:m.ledger,CAPREG_READ_ONLY_CEILING:'1'};
const doc=JSON.parse(execFileSync(python,['-m','capreg',...m.configs.flatMap(p=>['--config',p]),'resolve'],{cwd:m.root,env,encoding:'utf8',maxBuffer:4000000}));
const load=f=>import(pathToFileURL(path.join(m.sdk,'dist/esm',f)).href);
const {Client}=await load('client/index.js');const {StdioClientTransport}=await load('client/stdio.js');
const c=new Client({name:'registry-existing-library-verification',version:'0.8.0'});
const entries=[];
try{
 await c.connect(new StdioClientTransport({command:process.execPath,args:[path.join(m.root,'capreg/mcp_server.mjs'),m.sdk,python,m.profile,...m.configs],env,stderr:'pipe'}));
 for(const [id,receipt] of Object.entries(ledger.approvals)){
  if(receipt.method!=='reviewed-existing-library-manifest'||!receipt.clients.includes(m.client))continue;
  const entry=doc.capabilities[id];if(!entry)continue;
  const result=await c.callTool({name:'skill_read',arguments:{id}});
  const data=result.structuredContent??JSON.parse(result.content.find(x=>x.type==='text').text);
  const source=entry.locator.slice(5),bytes=fs.readFileSync(source),hash=crypto.createHash('sha256').update(bytes).digest('hex');
  entries.push({id,generated:true,verified:!result.isError&&data.sha256===hash&&data.body===bytes.toString('utf8').replaceAll('\r\n','\n'),sha256:hash,
                evidence:'MCP body and installed-file equality; not individual model invocation'});
 }
}finally{await c.close();}
const evidence={verified:entries.length>0&&entries.every(x=>x.verified),clientProfile:m.client,entries,rawBodiesPersisted:false};
fs.writeFileSync(out,JSON.stringify(evidence,null,2)+'\n');console.log(JSON.stringify({verified:evidence.verified,verifiedSkills:entries.filter(x=>x.verified).length}));process.exitCode=evidence.verified?0:2;
