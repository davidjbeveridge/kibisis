"""Regression coverage for global consolidation and project boundaries."""
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import skillq
from harnesses import INSTRUCTION, MARKER, configure_instructions, configure_launchers
from shared_library import consolidate


class SharedLibraryTests(unittest.TestCase):
    def test_direct_launchers_resolve_native_commands_and_preserve_scope(self):
        with TemporaryDirectory(prefix='skillq-test-') as temporary:
            home = Path(temporary).resolve()
            native = home/'native'
            native.mkdir()
            project = home/'project'
            project.mkdir()
            cli = home/'.local/bin/skillq'
            cli.parent.mkdir(parents=True)
            source = Path(__file__).with_name('skillq.py')
            cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{source}" "$@"\n')
            cli.chmod(0o755)
            env = {'HOME': str(home), 'PATH': str(native)}
            harnesses = ('claude', 'pi', 'opencode', 'fx', 'hermes')
            for name in harnesses:
                probe = native/name
                probe.write_text(f'#!{sys.executable}\n'
                                 'import json, os, sys\n'
                                 'print(json.dumps([os.getcwd(), sys.argv[1:], '
                                 'json.loads(os.getenv("OPENCODE_CONFIG_CONTENT", "{}"))]))\n')
                probe.chmod(0o755)

            def write(path, data, mode, component):
                self.assertEqual(component, 'automatic')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(mode)

            with patch.object(skillq, 'HOME', home), patch.dict(os.environ, env, clear=True):
                self.assertEqual(configure_launchers(write), list(harnesses))
                configure_launchers(lambda *_: self.fail('Bootstrap was not idempotent'))

            def launch(name, *args, **extra_env):
                result = subprocess.run(
                    ['/bin/bash', '--noprofile', '--norc', '-c',
                     '. "$HOME/.bashrc"; exec "$@"', 'probe', name, *args],
                    env={**env, **extra_env}, cwd=project, capture_output=True, text=True,
                    check=True, timeout=10)
                cwd, arguments, overlay = json.loads(result.stdout)
                self.assertEqual(Path(cwd), project)
                return arguments, overlay

            for name, options in {
                'claude': ['--disable-slash-commands', '--append-system-prompt', INSTRUCTION],
                'pi': ['--no-skills', '--append-system-prompt', INSTRUCTION],
                'fx': ['--context-limit', 'skill_catalog_bytes=0'],
            }.items():
                self.assertEqual(launch(name, '--model', 'selected')[0],
                                 [*options, '--model', 'selected'])
            args, overlay = launch('opencode', '--model', 'selected',
                                   OPENCODE_CONFIG_CONTENT='{"permission":{"bash":"ask"}}')
            self.assertEqual(args, ['--model', 'selected'])
            self.assertEqual(overlay['permission'], {'bash': 'ask', 'skill': 'deny'})
            self.assertTrue(overlay['instructions'][0].endswith('/INSTRUCTIONS.md'))
            self.assertEqual(launch('pi', 'install', 'source')[0], ['install', 'source'])
            self.assertEqual(launch('hermes', '--model', 'selected')[0], ['--model', 'selected'])
            self.assertEqual(launch('hermes', 'mcp', 'list')[0], ['mcp', 'list'])
            self.assertEqual(launch('claude', '--model', 'selected', SKILLQ_NATIVE_SKILLS='1')[0],
                             ['--model', 'selected'])

    def test_hermes_instructions_leave_native_config_and_external_dirs_untouched(self):
        with TemporaryDirectory(prefix='skillq-test-') as temporary:
            home = Path(temporary).resolve()
            native = home/'native'; native.mkdir()
            executable = native/'hermes'; executable.write_text('#!/bin/sh\nexit 0\n'); executable.chmod(0o755)
            config = home/'.hermes/config.yaml'; config.parent.mkdir()
            original = b'skills:\n  external_dirs:\n    - "/keep/this/path"\n'
            config.write_bytes(original)

            def write(path, data, mode):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(mode)

            with patch.object(skillq, 'HOME', home), patch.dict(os.environ, {'PATH': str(native)}, clear=True):
                configure_instructions(write)
                configure_instructions(lambda *_: self.fail('Instruction setup was not idempotent'))
            soul = home/'.hermes/SOUL.md'
            self.assertIn(MARKER, soul.read_text())
            self.assertIn('skillq search', soul.read_text())
            self.assertEqual(config.read_bytes(), original)

    def test_preserves_resources_paths_and_scope(self):
        with TemporaryDirectory(prefix='skillq-test-') as temporary:
            home = Path(temporary).resolve()
            with patch.object(skillq, 'HOME', home):
                shared = home/'.agents/skills'
                codex = home/'.codex/skills'
                claude = home/'.claude/skills'
                project = home/'project/.claude/skills'

                def skill(root, name, resource):
                    directory = root/name
                    directory.mkdir(parents=True)
                    (directory/'SKILL.md').write_text(
                        f'---\nname: {name}\ndescription: Fixture\n---\nInstructions\n')
                    (directory/'reference.txt').write_text(resource)
                    (directory/'agents').mkdir()
                    (directory/'agents/openai.yaml').write_text(
                        'policy:\n  allow_implicit_invocation: false\n')
                    return directory

                original = skill(shared, 'workflow', 'shared')
                duplicate = skill(codex, 'workflow', 'shared')
                variant = skill(claude, 'workflow', 'different')
                scoped = skill(project, 'project-only', 'project')
                later = skill(home/'.fx/skills', 'fresh', 'fx')
                config = {'roots': [], 'codex_keep': []}
                result = consolidate(config, [scoped, later])
                self.assertEqual(result['moved'], 1)
                self.assertEqual(later.resolve(), shared/'fresh')

                result = consolidate(config, scan_all=True)
                self.assertEqual(result['deduplicated'], 1)
                self.assertEqual(result['variants'], 1)
                self.assertEqual(duplicate.resolve(), original)
                self.assertTrue(variant.resolve().is_relative_to(shared))
                self.assertEqual((variant/'reference.txt').read_text(), 'different')
                self.assertFalse(scoped.is_symlink())
                self.assertFalse((shared/'project-only').exists())
                self.assertEqual(consolidate(config, scan_all=True)['moved'], 0)
