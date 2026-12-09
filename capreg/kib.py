"""Kibisis primary CLI. Legacy capreg and skillq interfaces remain available."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import __version__
from .core import RegistryError, canonical

SKILL_COMMANDS = {'search','read','stats','run','install','update','refresh-project','check-updates','sync-codex','auto-sync'}


def _print(doc):
    print(canonical(doc),end='')
    return 0


def _skills(argv):
    from .skills import skillq as engine
    script = Path(engine.__file__).resolve()
    env = os.environ.copy()
    env['KIBISIS_CLI'] = str(Path.home().resolve()/'.local/bin/kib')
    # Reuse the live legacy config if installed, with no copy of the inventory.
    # For code-only installation, discover native roots per invocation.
    config = Path(env.get('SKILLQ_CONFIG',str(Path.home()/'.config/skill-directory/config.json')))
    if config.is_file() or 'SKILLQ_CONFIG' in env or argv[0] in ('install','update','refresh-project','check-updates','run','auto-sync','sync-codex'):
        return subprocess.call([sys.executable,'-B',str(script),*argv],env=env)
    from .legacy_skills import _plan
    plan = _plan(project=str(Path.cwd()),include_native=True)
    with tempfile.TemporaryDirectory(prefix='kibisis-discovery-') as temp:
        path = Path(temp)/'config.json'
        path.write_text(json.dumps(plan['configuration']))
        path.chmod(0o600)
        env['SKILLQ_CONFIG'] = str(path)
        return subprocess.call([sys.executable,'-B',str(script),*argv],env=env)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ('--help','-h'):
        print('Kibisis '+__version__+'\n'
              'kib search|read|stats|run|install|update|refresh-project|check-updates|sync-codex|auto-sync  (skills)\n'
              'kib registry [capreg arguments]  (all registry commands)\n'
              'kib setup [--yes]  (guided, reviewed native migration)\n'
              'kib migrate [--help]  (review or apply legacy migration)\n'
              'kib update --check | --restore-project | --kibisis | --releases\n'
              'kib upgrade [--check | --version VERSION | --ref SHA | --source CHECKOUT]\n'
              'kib rollback [--release ID]  (code release only)\n'
              'kib doctor | sync | skills-setup | mcp-bridge | serve-operator-mcp\n'
              'Existing registry commands also work directly as kib subcommands.')
        return 0
    if argv == ['--version']:
        print(__version__)
        return 0
    try:
        if argv[0] == 'update' and len(argv) > 1:
            target = {'--check': 'check-updates', '--kibisis': 'upgrade',
                      '--releases': 'skill-release-tick', '--restore-project': 'refresh-project'}.get(argv[1])
            if target:
                argv = [target, *argv[2:]]
        command = argv[0]
        if command in SKILL_COMMANDS:
            return _skills(argv)
        if command == 'skills-setup':
            from .skills import skillq as engine
            return subprocess.call([sys.executable,'-B',str(Path(engine.__file__).with_name('install.py')),*argv[1:]])
        if command == 'registry':
            argv = argv[1:]
        elif command == 'sync':
            argv = ['daemon-tick',*argv[1:]]
        elif command in ('upgrade','rollback','doctor'):
            from . import kib_install as installer
            parser = argparse.ArgumentParser(prog='kib '+command)
            if command == 'upgrade':
                group = parser.add_mutually_exclusive_group()
                group.add_argument('--source')
                group.add_argument('--ref')
                group.add_argument('--version')
                group.add_argument('--check',action='store_true')
                args = parser.parse_args(argv[1:])
                return _print(installer.upgrade(args.source,args.ref,args.version,args.check))
            if command == 'rollback':
                parser.add_argument('--release')
                return _print(installer.rollback(parser.parse_args(argv[1:]).release))
            parser.parse_args(argv[1:])
            return _print(installer.doctor())
        elif command == 'setup':
            from .kib_setup import main as setup
            return setup(argv[1:])
        elif command == 'migrate':
            from .kib_migrate import main as migration
            return migration(argv[1:])
        elif command == 'serve-operator-mcp':
            from .operator_mcp import serve
            return serve(argv[1:])
        elif command == 'mcp-bridge':
            parser = argparse.ArgumentParser(prog='kib mcp-bridge')
            parser.add_argument('--node',required=True)
            parser.add_argument('--sdk-root',required=True)
            parser.add_argument('--profile',required=True)
            parser.add_argument('--config',required=True,action='append')
            args=parser.parse_args(argv[1:])
            if not Path(args.node).is_absolute() or not Path(args.node).is_file():
                raise RegistryError('existing reviewed Node executable required')
            from .runtime import mcp_command
            native=mcp_command(args.config,args.profile,args.sdk_root,node=args.node)
            os.execv(native[0],native)
        from .cli import main as registry
        return registry(argv)
    except (RegistryError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        # Do not display native config contents, subprocess stderr, or secrets.
        print('kib: operation blocked; inspect reviewed inputs, local paths and receipts.',file=sys.stderr)
        return 2
