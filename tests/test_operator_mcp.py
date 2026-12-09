import json
import os
import select
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from capreg.cli import build_parser
from capreg.kib import SKILL_COMMANDS
from capreg.operator_mcp import TRANSPORTS, command_manifest

ROOT = Path(__file__).resolve().parents[1]


class OperatorMcpTests(unittest.TestCase):
    def test_manifest_covers_each_operator_command(self):
        manifest = command_manifest()
        _, commands = build_parser()
        self.assertLessEqual(SKILL_COMMANDS, manifest.keys())
        self.assertTrue(TRANSPORTS.isdisjoint(manifest))
        for name in commands.keys() - TRANSPORTS:
            self.assertEqual(manifest[name]['argv'], ['registry', name])
        names = [name.replace('-', '_') for name in manifest]
        self.assertEqual(len(names), len(set(names)))

    def test_clean_install_checks_and_updates_through_native_installer(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            executable = home / 'npx'
            executable.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            executable.chmod(0o755)
            env = {**os.environ, 'HOME': temp, 'PATH': temp + os.pathsep + os.environ['PATH'],
                   'SKILLQ_CONFIG': str(home / 'absent.json')}
            for args, native in [
                (['check-updates', '--global', 'example'], ['check', '--global', 'example']),
                (['update', '--check', '--global', 'example'], ['check', '--global', 'example']),
                (['update', '--global', 'example'], ['update', '--global', 'example']),
                (['update', '--restore-project', '--dry-run'], ['experimental_install', '--force', '--dry-run']),
            ]:
                result = subprocess.run([sys.executable, str(ROOT / 'bin/kib'), *args],
                                        env=env, cwd=home, capture_output=True, text=True,
                                        check=True, timeout=10)
                self.assertEqual(result.stdout.splitlines(), ['skills', *native])

    @unittest.skipUnless(os.getenv('KIB_TEST_MCP_SDK'), 'set KIB_TEST_MCP_SDK to an installed SDK')
    def test_stdio_tools_and_allowlist(self):
        def request(ident, method, params=None):
            return {'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params or {}}

        messages = [
            request(1, 'initialize', {'protocolVersion': '2024-11-05',
                                      'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}),
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            request(2, 'tools/list'),
            request(3, 'tools/call', {'name': 'kib_version'}),
            request(4, 'tools/call', {'name': 'kib_harness_matrix'}),
            request(5, 'tools/call', {'name': 'kib_update', 'arguments': {'arguments': ['--kibisis']}}),
        ]
        with subprocess.Popen(
            [sys.executable, str(ROOT / 'bin/kib'), 'serve-operator-mcp',
             '--sdk-root', os.environ['KIB_TEST_MCP_SDK'], '--allow', 'version',
             '--allow', 'harness-matrix', '--allow', 'update'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as server:
            try:
                for message in messages:
                    server.stdin.write(json.dumps(message) + '\n')
                    server.stdin.flush()
                    if 'id' not in message:
                        continue
                    self.assertTrue(select.select([server.stdout], [], [], 10)[0], message['method'])
                    response = json.loads(server.stdout.readline())
                    self.assertEqual(response['id'], message['id'])
                    result = response['result']
                    if message['id'] == 2:
                        self.assertEqual({tool['name'] for tool in result['tools']},
                                         {'kib_version', 'kib_harness_matrix', 'kib_update'})
                    elif message['id'] in {3, 4}:
                        self.assertEqual(result['structuredContent']['exitCode'], 0)
                        self.assertTrue(result['structuredContent']['stdout'])
                    elif message['id'] == 5:
                        self.assertTrue(result['isError'])
            finally:
                server.terminate()
                server.wait(timeout=10)
