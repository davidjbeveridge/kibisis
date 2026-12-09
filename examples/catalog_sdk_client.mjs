// Disposable metadata-only MCP proof. No model, accounts or upstream execution.
import {pathToFileURL} from 'node:url';
import path from 'node:path';
const [sdkRoot,python,root,registry,profile,expectOptin='true']=process.argv.slice(2);
const load=file=>import(pathToFileURL(path.join(sdkRoot,'dist/esm',file)).href);
try {
  const {Client}=await load('client/index.js');
  const {StdioClientTransport}=await load('client/stdio.js');
  const client=new Client({name:'capreg-catalog-proof',version:'1.0.0'});
  try {
    await client.connect(new StdioClientTransport({command:python,cwd:root,stderr:'pipe',
      args:['-m','capreg','--config',registry,'serve-mcp','--profile',profile,'--sdk-root',sdkRoot]}));
    const tools=(await client.listTools()).tools;
    const optin=expectOptin==='true';
    if (tools.some(t=>t.name==='connector_catalog_search')!==optin) throw Error('Opt-in mismatch');
    const runnable=await client.callTool({name:'capability_search',arguments:{query:'reddit'}});
    if(runnable.isError || runnable.structuredContent.capabilities.length) throw Error('Catalog leaked to execution exposure');
    let row=null;
    if(optin) {
      const result=await client.callTool({name:'connector_catalog_search',arguments:{query:'reddit'}});
      if(result.isError) throw Error('Metadata discovery failed');
      row=result.structuredContent.connectors.find(r=>r.toolkit==='reddit');
      if(!row) throw Error('Named Reddit route missing');
      if(row.catalogRoute!=='connector.composio.reddit' || row.linked!=='unknown' || row.executionAdvertised!==false || row.approvedEnabled!==false || row.verifiedForHarness!==false) throw Error('Unsafe route claim');
    }
    console.log(JSON.stringify({connected:true,catalogToolAdvertised:optin,runnableRedditEntries:0,reddit:row,upstreamCalls:0,hostedSessions:0}));
  } finally {await client.close();}
} catch {console.error('Catalog SDK proof failed; raw diagnostics suppressed.');process.exitCode=2;}
