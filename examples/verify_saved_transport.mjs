// Direct installed-SDK transport check, distinct from real Codex model execution.
import {pathToFileURL} from 'node:url';
import path from 'node:path';
let raw='';for await(const chunk of process.stdin)raw+=chunk;
const p=JSON.parse(raw);const load=file=>import(pathToFileURL(path.join(p.sdk,'dist/esm',file)).href);
const {Client}=await load('client/index.js');const {StdioClientTransport}=await load('client/stdio.js');
const output={registryVerified:false,nativeGalliumVerified:false,rawResults:'suppressed'};
for(const name of ['registry','gallium']){
 const client=new Client({name:'capreg-readonly-integration-check',version:'0.7.0'});
 try{
  const transport=new StdioClientTransport({...p[name],stderr:'pipe'});await client.connect(transport,{timeout:20000});
  const result=await client.callTool(name==='registry'?{name:'capability_execute',arguments:{id:'cli.registry-peer',operation:'head',inputs:{}}}:{name:'web_status',arguments:{}},undefined,{timeout:25000});
  if(name==='registry'){
   const values=[];if(result.structuredContent)values.push(result.structuredContent);
   for(const c of result.content??[])if(c.type==='text'){try{values.push(JSON.parse(c.text));}catch{}}
   output.registryVerified=!result.isError&&values.some(v=>v.exitCode===0&&v.executed===true&&v.stdout?.trim()===p.expectedCommit);
  }else output.nativeGalliumVerified=!result.isError&&Boolean(result.content?.length||result.structuredContent);
 }catch(error){output[name+'Error']='transport or tool check failed; diagnostics suppressed';output[name+'Failure']={code:typeof error?.code==='number'?error.code:null,timeout:/timed out|timeout/i.test(String(error?.message)),connectionClosed:/closed/i.test(String(error?.message)),invalidSchema:/schema|validation|invalid/i.test(String(error?.message))};}
 finally{await client.close();}
}
output.verified=output.registryVerified&&output.nativeGalliumVerified;process.stdout.write(JSON.stringify(output));
process.exitCode=output.verified?0:2;
