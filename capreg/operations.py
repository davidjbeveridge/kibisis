"""Useful, explicitly scoped runtime operations and recoverable metadata updates.

Profiles are exposure filters for a trusted same-user environment, not a sandbox.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import tempfile
from .core import RegistryError, canonical, resolve, validate


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_json(path, value, expected=None):
    """Compare before replace; never follow a destination symlink. Keep exact backup."""
    path = Path(path).expanduser()
    if path.is_symlink():
        raise RegistryError('symlink destination refused')
    old = path.read_bytes() if path.exists() else None
    if expected is not None and hashlib.sha256(old or b'').hexdigest() != expected:
        raise RegistryError('concurrent edit; read and retry')
    data = canonical(value).encode()
    if old == data:
        return {'changed': False, 'sha256': hashlib.sha256(data).hexdigest()}
    backup = None
    if old is not None:
        backup = path.with_name(path.name + '.backup-' + hashlib.sha256(old).hexdigest()[:16])
        if backup.exists() and backup.read_bytes() != old:
            raise RegistryError('backup collision')
        if not backup.exists():
            with backup.open('xb') as f:
                f.write(old)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != old:
            raise RegistryError('concurrent edit; backup preserved')
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)
    return {'changed': True, 'sha256': hashlib.sha256(data).hexdigest(),
            'backup': str(backup) if backup else None}


def edit_registry(paths, target, ident=None, enabled=None, scope=None, route_id=None):
    from .core import load
    if scope is not None or route_id is not None:
        raise RegistryError('registry inference selection is retired; configure inference in the harness')
    selected = Path(target).expanduser().resolve()
    locations = [Path(p).expanduser().resolve() for p in paths]
    if selected not in locations:
        raise RegistryError('target must be one of the explicit input layers')
    old_hash = digest(selected)
    documents = [load(p) for p in locations]
    index = locations.index(selected)
    doc = documents[index]
    resolved = resolve(documents)
    if not ident or ident not in resolved['capabilities'] or type(enabled) is not bool:
        raise RegistryError('unknown capability or invalid enabled state')
    doc['capabilities'].setdefault(ident, {})['enabled'] = enabled
    resolve(documents)
    return atomic_json(selected, doc, old_hash)


def execute_cli(entry, operation, inputs=None):
    from .runtime import _minimal_env
    inputs = inputs or {}
    selected = entry.get('operations', {}).get(operation)
    if entry.get('kind') != 'cli' or not selected or entry.get('omissions'):
        raise RegistryError('operation not reviewed')
    executable = Path(entry.get('locator', '')).expanduser()
    if not executable.is_absolute() or not executable.is_file():
        raise RegistryError('executable missing')
    needed = {a[1:-1] for a in selected['args'] if re.fullmatch(r'\{[a-z][a-z0-9_]*\}', a)}
    if set(inputs) != needed:
        raise RegistryError('operation input names do not match')
    for value in inputs.values():
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./ :+-]{0,199}', value):
            raise RegistryError('invalid operation input')
    argv = [str(executable), *[inputs.get(a[1:-1], a) if a.startswith('{') else a for a in selected['args']]]
    cwd = Path(entry['cwd']).expanduser() if entry.get('cwd') else None
    try:
        result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                                timeout=selected.get('timeout', 20), env=_minimal_env())
    except (OSError, subprocess.SubprocessError):
        raise RegistryError('CLI invocation failed or timed out; diagnostics suppressed') from None
    if result.returncode or len(result.stdout) > 1_000_000:
        raise RegistryError('CLI operation failed or exceeded output bound; diagnostics suppressed')
    return {'operation': operation, 'stdout': result.stdout, 'exitCode': 0, 'executed': True}


def read_skill(entry):
    if entry.get('kind') != 'skill' or entry.get('omissions') or not entry.get('locator', '').startswith('file:'):
        raise RegistryError('reviewed file skill required')
    path = Path(entry['locator'][5:]).expanduser().resolve()
    if path.name != 'SKILL.md' or not path.is_file() or path.stat().st_size > 1_000_000:
        raise RegistryError('skill missing or too large')
    return {'body': path.read_text(), 'sha256': digest(path), 'source': str(path), 'resourceRoot': str(path.parent), 'cached': False}


def upstream(entry, sdk_root, operation, tool=None, arguments=None, client=None):
    if entry.get('catalog') or entry.get('kind') not in ('mcp', 'connector') or entry.get('omissions'):
        raise RegistryError('reviewed MCP required')
    if operation == 'call' and tool not in entry.get('tools', []):
        raise RegistryError('upstream tool not in reviewed tool exposure')
    if entry.get('url','').startswith('http://') or entry.get('runtimeScope')=='host-local':
        from .local_http import dispatch
        from .managed import machine_state,readiness,fingerprint
        state=machine_state(os.environ.get('CAPREG_MACHINE_STATE',''))
        receipts=[r for r in state['approvals'].values() if r.get('entrySha256')==fingerprint(entry)]
        if not client or len(receipts)!=1 or readiness(entry,receipts[0],client) is not None:
            raise RegistryError('local service requires reviewed machine-local activation')
        return dispatch(entry,receipts[0],operation,tool,arguments)
    if entry.get('url') and not entry['url'].startswith('https://'):
        raise RegistryError('hosted MCP requires HTTPS')
    import shutil
    command = [shutil.which('node') or 'node', str(Path(__file__).with_name('upstream.mjs')), str(Path(sdk_root).expanduser().resolve())]
    payload = {'connection': {k: entry[k] for k in ('command', 'args', 'url') if k in entry},
               'operation': operation, 'tool': tool, 'arguments': arguments or {}, 'tools': entry.get('tools', [])}
    if entry.get('secretRefs'):
        # Only a locally approved binding can inject a bearer; never serialize its value.
        from .managed import machine_state, readiness, fingerprint
        state = machine_state(os.environ.get('CAPREG_MACHINE_STATE', ''))
        matches = [r for r in state['approvals'].values() if r.get('entrySha256') == fingerprint(entry)]
        if not client or not matches or not any(readiness(entry, r, client) is None for r in matches):
            raise RegistryError('hosted binding needs local approval and sign-in')
        if not entry.get('url', '').startswith('https://') or entry.get('command'):
            raise RegistryError('protected bearer binding requires an HTTPS endpoint')
        payload['connection']['bearerEnv'] = entry['secretRefs']['bearer'][4:]
    try:
        result = subprocess.run(command, input=json.dumps(payload), capture_output=True, text=True, timeout=35)
        if result.returncode: raise RegistryError('upstream failed; diagnostics suppressed')
        if entry.get('secretRefs') and os.environ[entry['secretRefs']['bearer'][4:]] in result.stdout:
            raise RegistryError('upstream echoed a protected binding; result suppressed')
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise RegistryError('upstream connection failed; diagnostics suppressed') from None


def inference(doc, prompt, project=None, stream=False):
    raise RegistryError('registry inference is retired; use the harness or a separate operator configuration')
