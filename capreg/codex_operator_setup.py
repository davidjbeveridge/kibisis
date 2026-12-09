"""Plan and apply an additive global Codex operator MCP registration."""
import json
from pathlib import Path
import shutil
import subprocess

from .core import RegistryError
from .kib_install import launcher, lock

NAME = 'kibisis'


def _servers(codex):
    result = subprocess.run([codex, 'mcp', 'list', '--json'], capture_output=True,
                            text=True, check=True, timeout=15, cwd=Path.home())
    return {entry['name']: entry for entry in json.loads(result.stdout)}


def _flag(args, name):
    if name in args and args.index(name) + 1 < len(args):
        return args[args.index(name) + 1]
    return None


def _sdk(path):
    if not path:
        return None
    root = Path(path).expanduser()
    if not root.is_absolute():
        return None
    root = root.resolve()
    if all((root / 'dist/esm/server' / file).is_file() for file in ('mcp.js', 'stdio.js')):
        if len(root.parents) > 1 and (root.parents[1] / 'zod/index.js').is_file():
            return str(root)
    return None


def plan(sdk_root=None):
    codex = shutil.which('codex')
    if not codex:
        return {'status': 'blocked', 'reason': 'Codex CLI unavailable'}
    codex = str(Path(codex).absolute())
    try:
        servers = _servers(codex)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return {'status': 'blocked', 'reason': 'Codex MCP inventory unavailable'}
    stable = str(launcher())
    existing = servers.get(NAME)
    if existing is not None:
        transport = existing.get('transport', {})
        if (transport.get('command') == stable and
                (transport.get('args') or [])[:1] == ['serve-operator-mcp']):
            return {'status': 'registered' if existing.get('enabled') else 'disabled'}
        return {'status': 'blocked', 'reason': 'Existing kibisis entry is owned by the user'}

    bridge = servers.get('capability_registry', {}).get('transport', {})
    bridge_args = bridge.get('args') or []
    if bridge.get('command') != stable or bridge_args[:1] != ['mcp-bridge']:
        bridge_args = []
    node = _flag(bridge_args, '--node') or shutil.which('node')
    if not node or not Path(node).is_absolute() or not Path(node).is_file():
        return {'status': 'blocked', 'reason': 'Existing Node executable required'}
    sdk = _sdk(sdk_root if sdk_root is not None else _flag(bridge_args, '--sdk-root'))
    if not sdk:
        return {'status': 'blocked', 'reason': 'Pass --operator-sdk-root with an installed MCP SDK directory'}
    return {'status': 'add', 'codex': codex, 'command': stable,
            'args': ['serve-operator-mcp', '--node', node, '--sdk-root', sdk, '--all']}


def apply(registration, sdk_root=None):
    with lock():
        # Recheck the name and the reviewed runtime after the confirmation prompt.
        if plan(sdk_root) != registration:
            raise RegistryError('Codex operator MCP setup changed; rerun kib setup')
        codex = registration['codex']
        command = registration['command']
        args = registration['args']
        subprocess.run([codex, 'mcp', 'add', NAME, '--', command, *args],
                       capture_output=True, check=True, timeout=20, cwd=Path.home())
        entry = _servers(codex).get(NAME, {})
        transport = entry.get('transport', {})
        if not entry.get('enabled') or transport.get('command') != command or transport.get('args') != args:
            raise RegistryError('Codex operator MCP registration could not be verified')
    return {'status': 'registered', 'name': NAME}
