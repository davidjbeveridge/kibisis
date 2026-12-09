"""Explicitly trusted local operator MCP entry point."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys

from . import __version__
from .cli import build_parser
from .core import RegistryError
from .kib import SKILL_COMMANDS

# These are transports or internal request handlers, not operator commands.
TRANSPORTS = {'runtime-tool', 'serve-mcp'}
PRIMARY = {
    'search': 'Search the local skill catalog.',
    'read': 'Read a skill and locate its resources.',
    'stats': 'Inspect skill catalog statistics.',
    'run': 'Run a native harness in noninteractive mode.',
    'install': 'Install skills and record their upstream sources through the skills installer.',
    'update': 'Refresh installed skills from the installer lockfiles.',
    'refresh-project': 'Restore project skills from the installer lockfile, including local copies.',
    'check-updates': 'Check the installer lockfiles against recorded upstream skill sources.',
    'sync-codex': 'Refresh plugged-in skill discovery and synchronize Codex skill policies.',
    'auto-sync': 'Synchronize local skill registrations and policies.',
    'skills-setup': 'Set up the local skill integration.',
    'setup': 'Preview or apply guided Kibisis setup.',
    'migrate': 'Plan, apply or roll back a legacy integration migration.',
    'upgrade': 'Check or install a Kibisis code release.',
    'rollback': 'Restore a previous Kibisis code release.',
    'doctor': 'Verify the local Kibisis installation.',
    'sync': 'Run reviewed machine-local orchestration lanes.',
    'version': 'Print the running Kibisis version.',
}


def command_manifest():
    parser, commands = build_parser()
    manifest = {
        name: {'argv': ['registry', name], 'description': command.description or
               f'Run the Kibisis registry {name} operation.', 'registry': True}
        for name, command in commands.items() if name not in TRANSPORTS
    }
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for choice in action._choices_actions:
                if choice.dest in manifest:
                    manifest[choice.dest]['description'] = choice.help
    for name, description in PRIMARY.items():
        manifest[name] = {'argv': ['--version' if name == 'version' else name],
                          'description': description, 'registry': False}
    assert SKILL_COMMANDS <= manifest.keys()
    return manifest


def serve(argv):
    manifest = command_manifest()
    parser = argparse.ArgumentParser(
        prog='kib serve-operator-mcp',
        description='Serve selected CLI operations to a trusted local MCP client over stdio.')
    parser.add_argument('--sdk-root', required=True)
    parser.add_argument('--node', default=shutil.which('node'))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument('--allow', action='append', choices=sorted(manifest), metavar='COMMAND')
    selection.add_argument('--all', action='store_true', help='Grant the client every operator command')
    args = parser.parse_args(argv)
    sdk = Path(args.sdk_root).expanduser().resolve()
    if not (sdk / 'dist/esm/server/mcp.js').is_file() or not args.node:
        raise RegistryError('installed Node and MCP SDK required')
    node = Path(args.node).expanduser()
    if not node.is_absolute() or not node.is_file():
        raise RegistryError('existing absolute Node path required')
    selected = manifest if args.all else {name: manifest[name] for name in args.allow}
    package_root = Path(__file__).resolve().parents[1]
    script = Path(__file__).with_name('operator_mcp.mjs')
    os.execv(node, [str(node), str(script), str(sdk), sys.executable, str(package_root),
                    __version__, json.dumps(selected)])
