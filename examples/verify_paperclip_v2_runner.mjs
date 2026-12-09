// Invoke the actual installed Runner driver against a disposable V2 server.
// No version bypass, auth rewrite, server shim or installed-source edit is used.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
const [driverPath,binary,root,out]=process.argv.slice(2);
fs.mkdirSync(root,{recursive:true,mode:0o700});const work=path.join(root,'workspace');fs.mkdirSync(work,{mode:0o700});
const {OpenCodeServerDriver,QUALIFIED_OPENCODE_VERSION}=await import(pathToFileURL(driverPath).href);
const statuses={},formats={},spawned=[];let session;
const evidence={installedDriver:driverPath,qualifiedVersion:QUALIFIED_OPENCODE_VERSION,
                actualEndToEndCompatible:false,sourceModified:false,versionCheckBypassed:false,
                authRewritten:false,providerCallsSent:0,rawDiagnosticsPersisted:false};
const driver=new OpenCodeServerDriver({model:'capreg/Qwen3.5-9B-4bit',permissionMode:'deny',command:binary,
 runtimeDirectory:path.join(root,'runtime'),environment:{PATH:process.env.PATH,LANG:'en_US.UTF-8'},
 onSpawn:async meta=>{spawned.push(meta.pid);},
 fetch:async(...args)=>{const response=await fetch(...args);const key=new URL(String(args[0])).pathname+':'+response.status;statuses[key]=(statuses[key]??0)+1;
  const text=await response.clone().text();let shape;
  try{const data=JSON.parse(text);shape=Array.isArray(data)?'JSON array':'JSON '+typeof data;}catch{shape=text.trim().startsWith('<')?'HTML':'non-JSON';}
  formats[shape]=(formats[shape]??0)+1;return response;}});
try{
 const config=await driver.validateConfig({model:'capreg/Qwen3.5-9B-4bit',command:binary,permissionMode:'deny'});
 evidence.configAccepted=config.ok;
 session=await driver.openSession({runId:'registry-v2-qualification',normalizedSessionId:'registry-v2-qualification',workingDirectory:work});
 evidence.sessionOpened=true;
}catch(error){
 const message=String(error);
 evidence.blocker=message.includes('provider_initialize_timeout')?'installed Runner failed its V1 health/auth contract against V2':message.includes('question-conformance-qualified')?'installed Runner rejects the V2 version at its exact V1 qualification gate':'installed Runner could not open a V2 session';
 evidence.versionGateObserved=message.includes('question-conformance-qualified');
}finally{
 if(session)await session.close({reason:'isolated qualification complete',force:true});
 for(const pid of spawned){try{process.kill(-pid,'SIGKILL');}catch{}}
 evidence.httpStatuses=statuses;evidence.responseFormats=formats;evidence.spawnCount=spawned.length;
 fs.writeFileSync(out,JSON.stringify(evidence,null,2)+'\n',{mode:0o600});
}
console.log(JSON.stringify(evidence));
