#!/usr/bin/env node
'use strict';
const { spawnSync } = require('node:child_process');
const path = require('node:path');
if (process.platform !== 'darwin' && process.platform !== 'linux') {
  console.error('Kibisis currently supports macOS and Linux.');
  process.exit(2);
}
const args = process.argv.slice(2);
if (args.length && args[0] !== '--setup' && !(args.length === 1 && ['--help', '-h', '--version'].includes(args[0]))) {
  console.error('npx installs the package; use the installed kib CLI for other commands.');
  process.exit(2);
}
if (args[0] === '--version') {
  console.log(require('../package.json').version);
  process.exit(0);
}
if (args[0] === '--help' || args[0] === '-h') {
  console.log('Kibisis installer. Run without arguments to install or upgrade user-local code. Pass --setup to review native integrations afterward.');
  process.exit(0);
}
const candidates = ['python3.14','python3.13','python3.12','python3.11','python3'];
let python = null;
for (const candidate of candidates) {
  const probe = spawnSync(candidate, ['-I','-B','-c','import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)'], {stdio:'ignore',timeout:5000});
  if (probe.status === 0) { python = candidate; break; }
}
if (!python) {
  console.error('Python 3.11+ is required. Install Python, then rerun npx.');
  process.exit(2);
}
const result = spawnSync(python, ['-I','-B',path.join(__dirname,'bootstrap.py'), ...args], {stdio:'inherit'});
process.exit(result.status === null ? 2 : result.status);
