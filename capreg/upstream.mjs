import {pathToFileURL} from 'node:url';
import path from 'node:path';
const root = process.argv[2];
const load = file => import(pathToFileURL(path.join(root,'dist/esm',file)).href);
try {
  let raw=''; for await (const chunk of process.stdin) raw+=chunk;
  const p=JSON.parse(raw), {Client}=await load('client/index.js');
  let transport;
  if(p.connection.command) {
    const {StdioClientTransport}=await load('client/stdio.js');
    transport=new StdioClientTransport({...p.connection,stderr:'pipe'});
  } else {
    const {StreamableHTTPClientTransport}=await load('client/streamableHttp.js');
    const bearer=p.connection.bearerEnv ? process.env[p.connection.bearerEnv] : undefined;
    if(p.connection.bearerEnv && !bearer)throw new Error('Missing protected binding');
    // Prevent credential forwarding across redirects, including same-origin redirects.
    transport=new StreamableHTTPClientTransport(new URL(p.connection.url), {
      requestInit:bearer ? {headers:{Authorization:'Bearer '+bearer},redirect:'error'} : {redirect:'error'},
    });
  }
  const client=new Client({name:'capreg-upstream',version:'0.4.0'});
  try {
    await client.connect(transport);
    let result;
    if(p.operation==='list') {
      const tools=[]; let cursor; let pages=0;const seen=new Set();
      do { if(++pages>100 || (cursor && seen.has(cursor)))throw new Error('Invalid upstream pagination');if(cursor)seen.add(cursor); const page=await client.listTools({cursor});tools.push(...page.tools.filter(t=>p.tools.includes(t.name)));cursor=page.nextCursor; } while(cursor && tools.length<1000);
      result={tools};
    } else result=await client.callTool({name:p.tool,arguments:p.arguments},undefined,{timeout:25000});
    process.stdout.write(JSON.stringify(result));
  } finally {await client.close();}
} catch {process.stderr.write('Upstream MCP operation failed.\n');process.exitCode=2;}
