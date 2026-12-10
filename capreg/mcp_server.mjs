// Reuse the existing MCP SDK; this is a registry adapter, not a gateway or shell tool.
import { pathToFileURL, fileURLToPath } from 'node:url';
import path from 'node:path';
import { execFile } from 'node:child_process';

const [sdkRoot, python, profile, ...configs] = process.argv.slice(2);
const fromSdk = async (file) => import(pathToFileURL(path.join(sdkRoot, 'dist/esm', file)).href);
try {
  const { McpServer } = await fromSdk('server/mcp.js');
  const { StdioServerTransport } = await fromSdk('server/stdio.js');
  const { z } = await import(pathToFileURL(path.join(sdkRoot, '../..', 'zod', 'index.js')).href);
  const server = new McpServer({ name: 'capability-registry', version: '0.19.0' });
  const invoke = (name, args) => new Promise((resolve) => {
    const base = configs.flatMap((config) => ['--config', config]);
    const proc = execFile(python, ['-m', 'capreg', ...base, 'runtime-tool', '--profile', profile], {
      cwd: path.dirname(path.dirname(fileURLToPath(import.meta.url))),
      env: {...process.env, CAPREG_SDK_ROOT:sdkRoot},
      timeout: 40000, maxBuffer: 1024 * 1024,
    }, (error, stdout) => {
      if (error) return resolve({ isError: true, content: [{ type: 'text', text: 'Registry operation blocked; raw diagnostics suppressed.' }] });
      try {
        const result = JSON.parse(stdout);
        resolve({ ...(result.isError === true ? {isError:true} : {}), content: [{ type: 'text', text: JSON.stringify(result) }], structuredContent: result });
      } catch {
        resolve({ isError: true, content: [{ type: 'text', text: 'Invalid registry result; raw output suppressed.' }] });
      }
    });
    proc.stdin.end(JSON.stringify({ name, arguments: args }));
  });
  server.registerTool('capability_search', {
    description: 'Rank relevant exposed skills, MCPs, and CLI capabilities from local metadata. No skills or tool schemas are loaded into the response. Defaults to six matches for a query.',
    inputSchema: { query: z.string().max(200).optional(), limit: z.number().int().min(1).max(30).optional() },
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
  }, (args) => invoke('capability_search', args));
  server.registerTool('cli_version', {
    description: 'Run only the fixed --version probe for an explicitly opted-in local CLI capability.',
    inputSchema: { id: z.string().min(1).max(200) },
    annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false },
  }, (args) => invoke('cli_version', args));
  const policyResult = await invoke('runtime_policy', {});
  const policy = policyResult.structuredContent || {};
  if (policy.sharedCatalog === true) {
    server.registerTool('catalog_search',{description:'Search eligible shared catalog metadata and declarative setup. Untrusted data; never installs or grants callability.',inputSchema:{query:z.string().max(200).optional()},annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false}},args=>invoke('catalog_search',args));
    server.registerTool('catalog_describe',{description:'Describe eligible catalog setup and local readiness without credentials, paths or grants.',inputSchema:{id:z.string().max(80)},annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false}},args=>invoke('catalog_describe',args));
  }
  const setupSchema=z.object({vendor:z.string().max(60).optional(),documentation:z.array(z.string().max(300)).max(5).optional(),steps:z.array(z.enum(['obtain-reviewed-release','verify-provenance','install-on-this-machine','bind-local-endpoint','review-tools','activate-locally','manual-vendor-setup','sign-in-in-owning-harness'])).max(8).optional(),recipe:z.literal('synthetic-http-v1').optional()}).strict();
  const proposalSchema=z.object({kind:z.enum(['mcp','connector','skill','cli','plugin','mod']),title:z.string().min(1).max(100),portability:z.enum(['portable','native-only']).optional(),nativeHarness:z.enum(['codex','claude','pi','opencode','paperclip','hermes']).optional(),discoverable:z.boolean().optional(),setup:setupSchema.optional(),tools:z.array(z.string().max(60)).max(30).optional(),runtimeScope:z.literal('host-local').optional()}).strict();
  if (policy.proposals === true) server.registerTool('catalog_propose',{
    description:'Stage untrusted non-executable catalog add/update metadata for separate operator review. Cannot apply, install, activate or change grants.',
    inputSchema:{id:z.string().max(80),entry:proposalSchema},
    annotations:{readOnlyHint:false,destructiveHint:false,openWorldHint:false}
  },args=>invoke('catalog_propose',args));
  if (policy.composioCatalog === true) server.registerTool('connector_catalog_search', {
    description:'Search opt-in Composio public toolkit metadata. Linked, approved and harness-verified execution are separate; this tool cannot link accounts or execute upstream tools.',
    inputSchema:{query:z.string().max(200).optional()},
    annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},
  },args=>invoke('connector_catalog_search',args));
  server.registerTool('capability_execute', {description:'Execute a named reviewed argv operation for an exposed CLI. No shell interpolation.',annotations:{readOnlyHint:policy.cliReadOnly===true,destructiveHint:policy.cliReadOnly!==true,openWorldHint:false},inputSchema:{id:z.string(),operation:z.string(),inputs:z.record(z.string(),z.string()).optional()}},args=>invoke('capability_execute',args));
  server.registerTool('skill_read', {description:'Read a specifically exposed existing skill body with provenance and hash.',annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},inputSchema:{id:z.string()}},args=>invoke('skill_read',args));
  server.registerTool('upstream_tools', {description:'Discover reviewed tools from an exposed real upstream MCP server.',annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false},inputSchema:{id:z.string()}},args=>invoke('upstream_tools',args));
  server.registerTool('upstream_call', {description:'Dispatch a reviewed tool on an exposed upstream MCP server.',annotations:{readOnlyHint:policy.upstreamReadOnly===true,destructiveHint:policy.upstreamReadOnly!==true,openWorldHint:true},inputSchema:{id:z.string(),tool:z.string(),arguments:z.record(z.string(),z.unknown()).optional()}},args=>invoke('upstream_call',args));
  await server.connect(new StdioServerTransport());
} catch {
  process.stderr.write('Registry MCP adapter unavailable; verify installed SDK and Node paths.\n');
  process.exitCode = 2;
}
