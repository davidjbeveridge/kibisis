// Explicit read-only requests only. Never persist returned bodies or diagnostics.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
const [manifestPath,requestsPath,python]=process.argv.slice(2);
const entries=[];let client;
try {
  const m=JSON.parse(fs.readFileSync(manifestPath,'utf8'));
  const requests=JSON.parse(fs.readFileSync(requestsPath,'utf8'));
  const load=f=>import(pathToFileURL(path.join(m.sdk,'dist/esm',f)).href);
  const {Client}=await load('client/index.js');const {StdioClientTransport}=await load('client/stdio.js');
  client=new Client({name:'registry-operator-read-smoke',version:'0.11.0'});
  await client.connect(new StdioClientTransport({command:process.execPath,stderr:'pipe',env:process.env,
    args:[path.join(m.root,'capreg/mcp_server.mjs'),m.sdk,python,m.profile,...m.configs]}));
  for(const r of requests) {
    const result=await client.callTool({name:r.name,arguments:r.arguments});
    const data=result.structuredContent;
    let ok=!result.isError && data && data.isError!==true;
    if(r.assertion==='skill-sha256') ok=ok && data.sha256===r.expectedSha256 && typeof data.body==='string';
    else if(r.assertion==='git-head') ok=ok && data.executed===true && data.exitCode===0 && /^[a-f0-9]{40,64}\s*$/.test(data.stdout);
    else if(r.assertion==='mcp-success') ok=ok && Array.isArray(data.content);
    else if(r.assertion==='catalog-metadata-only') {
      const row=data?.connectors?.find(c=>c.toolkit===r.arguments.query);
      ok=ok && row?.linked===r.expectedLinked && row?.executionAdvertised===false && row?.approvedEnabled===false;
    }
    else ok=false;
    entries.push({id:r.arguments.id??'metadata.composio-catalog',verified:Boolean(ok),evidence:'Explicit allowlisted registry MCP read; not native model execution'});
    if(!ok)break;
  }
} catch { /* No raw runtime/provider/model diagnostics leave this process. */ }
finally {if(client)await client.close().catch(()=>{});}
console.log(JSON.stringify({verified:entries.length>0 && entries.every(e=>e.verified),entries,rawBodiesPersisted:false}));
