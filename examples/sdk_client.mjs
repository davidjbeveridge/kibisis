// Real installed SDK client; reports only allowlisted evidence, never native logs.
import { pathToFileURL } from 'node:url';
import path from 'node:path';
const [sdkRoot, python, registryRoot, registry, profile] = process.argv.slice(2);
const load = (file) => import(pathToFileURL(path.join(sdkRoot, 'dist/esm', file)).href);
try {
  const { Client } = await load('client/index.js');
  const { StdioClientTransport } = await load('client/stdio.js');
  const transport = new StdioClientTransport({command:python,
    args:['-m','capreg','--config',registry,'serve-mcp','--profile',profile,'--sdk-root',sdkRoot],
    cwd:registryRoot, stderr:'pipe'});
  const client = new Client({name:'capreg-integration-test',version:'1.0.0'});
  try {
    await client.connect(transport);
    const tools = await client.listTools();
    const search = await client.callTool({name:'capability_search',arguments:{query:'node'}});
    const probe = await client.callTool({name:'cli_version',arguments:{id:'cli.node'}});
    const denied = await client.callTool({name:'cli_version',arguments:{id:'cli.aws'}});
    if (search.isError || probe.isError || !denied.isError) throw new Error('Unexpected tool result');
    const version = probe.structuredContent.version;
    if (!/^v[0-9]+\.[0-9]+\.[0-9]+/.test(version)) throw new Error('Invalid version');
    console.log(JSON.stringify({connected:true, tools:tools.tools.map(t=>t.name),
      searchMatches:search.structuredContent.capabilities.map(c=>c.id),
      nodeVersion:version, unexposedProbeBlocked:denied.isError}));
  } finally { await client.close(); }
} catch {
  console.error('SDK integration check failed; raw output suppressed.');
  process.exitCode=2;
}
