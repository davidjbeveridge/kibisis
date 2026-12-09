import { spawn } from 'node:child_process';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [sdk, python, packageRoot, version, manifest] = process.argv.slice(2);
const loadSdk = (file) => import(pathToFileURL(path.join(sdk, 'dist/esm', file)).href);
const { McpServer } = await loadSdk('server/mcp.js');
const { StdioServerTransport } = await loadSdk('server/stdio.js');
const { z } = await import(pathToFileURL(path.join(sdk, '../..', 'zod', 'index.js')).href);

const server = new McpServer({ name: 'kibisis-operator', version });
const running = new Set();
const maxOutputBytes = 1024 * 1024;
const timeoutMs = 5 * 60 * 1000;
const launchKib = [
  '-I', '-B', '-c',
  'import sys; sys.path.insert(0, sys.argv.pop(1)); from capreg.kib import main; sys.exit(main())',
  packageRoot,
];

function call(argv, signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) {
      resolve(failure('Operation cancelled.'));
      return;
    }
    const proc = spawn(python, [...launchKib, ...argv], {
      detached: true,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    const chunks = [];
    let size = 0;
    let reason;
    function stop(message) {
      reason ??= message;
      if (!proc.pid) return;
      try {
        process.kill(-proc.pid, 'SIGKILL');
      } catch (error) {
        if (error.code !== 'ESRCH') throw error;
      }
    }
    const cancel = () => stop('Operation cancelled.');
    running.add(cancel);
    const timer = setTimeout(() => stop('Operation exceeded the time limit.'), timeoutMs);
    signal?.addEventListener('abort', cancel, { once: true });
    proc.stdout.on('data', (chunk) => {
      size += chunk.length;
      if (size > maxOutputBytes) stop('Operation exceeded the output limit.');
      else chunks.push(chunk);
    });
    proc.on('error', () => { reason ??= 'Kibisis could not be started.'; });
    proc.on('close', (code) => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', cancel);
      running.delete(cancel);
      if (reason) {
        resolve(failure(reason));
        return;
      }
      const stdout = Buffer.concat(chunks).toString('utf8');
      const result = { exitCode: code, stdout };
      resolve({
        ...(code === 0 ? {} : { isError: true }),
        content: [{ type: 'text', text: stdout || `Kibisis exited with status ${code}.` }],
        structuredContent: result,
      });
    });
  });
}

function failure(text) {
  return { isError: true, content: [{ type: 'text', text }] };
}

for (const [name, spec] of Object.entries(JSON.parse(manifest))) {
  const inputSchema = {
    arguments: z.array(z.string().max(16384).refine((value) => !value.includes('\0')))
      .max(128).optional().describe('Arguments after the command. Pass ["--help"] for usage.'),
  };
  if (spec.registry) {
    inputSchema.configs = z.array(z.string().min(1).max(4096).refine((value) => !value.includes('\0')))
      .max(16).optional().describe('Registry layers in CLI order.');
  }
  server.registerTool(`kib_${name.replaceAll('-', '_')}`, {
    description: spec.description,
    inputSchema,
    annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: true },
  }, (args, { signal }) => {
    if (name === 'update' && ['--check', '--kibisis', '--releases', '--restore-project'].includes(args.arguments?.[0])) {
      return failure('Use the corresponding check-updates, upgrade, skill-release-tick, or refresh-project tool.');
    }
    const flags = (args.configs ?? []).map((config) => `--config=${config}`);
    const argv = spec.registry
      ? [spec.argv[0], ...flags, spec.argv[1], ...(args.arguments ?? [])]
      : [...spec.argv, ...(args.arguments ?? [])];
    return call(argv, signal);
  });
}

process.stdin.once('end', () => {
  for (const cancel of running) cancel();
});
await server.connect(new StdioServerTransport());
