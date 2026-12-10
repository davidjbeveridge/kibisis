"""Shared installer commands and selective profiles for local harnesses."""
import json
import os
from pathlib import Path
import shutil

import skillq as q

INSTRUCTION_FILES = {
    'claude': '.claude/CLAUDE.md',
    'pi': '.pi/agent/AGENTS.md',
    'opencode': '.config/opencode/AGENTS.md',
    'fx': '.fx/AGENTS.md',
    'hermes': '.hermes/SOUL.md',
}
INSTRUCTION = ('Before specialized work, run `~/.local/bin/skillq search "<task keywords>"` '
               'and read the relevant result with `~/.local/bin/skillq read <qualified-id>`. '
               'Keep skills scoped to the current project. Use `skillq install` or '
               '`skillq update` to manage shared skills.')
MARKER = '## Shared skill discovery'
LAUNCHER_MARKER = '# Skillq direct launchers'
MAINTENANCE = {
    'pi': {'install', 'remove', 'uninstall', 'update', 'list', 'config', 'auth', 'mcp'},
    'claude': {'auth', 'doctor', 'install', 'mcp', 'plugin', 'setup-token', 'update', 'upgrade'},
    'opencode': {'auth', 'completion', 'mcp', 'providers', 'uninstall', 'upgrade'},
    'fx': {'doctor', 'help', 'login', 'logout', 'mcp', 'setup', 'upgrade'},
    'hermes': {'auth', 'config', 'doctor', 'mcp', 'plugins', 'setup', 'skills', 'uninstall', 'update'},
}


def launcher_directory():
    return q.HOME/'.local/share/skill-directory/bin'


def native_executable(harness):
    """Resolve through the caller's PATH, skipping our own launcher directory."""
    shims = launcher_directory().resolve()
    entries = os.get_exec_path()
    native_path = os.pathsep.join(entry for entry in entries if Path(entry).resolve() != shims)
    return shutil.which(harness, path=native_path) if native_path else None


def configure_launchers(write):
    """Keep package-managed executables in place and install shell PATH shims."""
    directory = launcher_directory()
    installed = []
    for harness in INSTRUCTION_FILES:
        if not native_executable(harness):
            continue
        path = directory/harness
        script = f'#!/bin/sh\n{LAUNCHER_MARKER}\nexec "$HOME/.local/bin/skillq" run {harness} "$@"\n'
        if path.is_symlink() or (path.exists() and LAUNCHER_MARKER not in path.read_text()):
            raise ValueError(f'Unrelated launcher already exists: {path}')
        if not path.is_file() or path.read_text() != script:
            write(path, script.encode(), 0o755, 'automatic')
        installed.append(harness)
    if not installed:
        return installed

    path = '$HOME/.local/share/skill-directory/bin'
    block = (f'{LAUNCHER_MARKER}\n'
             f'if [ -d "{path}" ]; then\n'
             f'    case "$PATH:" in\n'
             f'        "{path}:"*) ;;\n'
             f'        *) export PATH="{path}:$PATH" ;;\n'
             '    esac\n'
             'fi\n')
    for name in ('.bashrc', '.bash_profile', '.zprofile', '.zshrc'):
        profile = q.HOME/name
        if profile.is_symlink():
            continue
        current = profile.read_text() if profile.exists() else ''
        if LAUNCHER_MARKER in current:
            continue
        updated = current.rstrip('\n')+'\n\n'+block if current else block
        write(profile, updated.encode(), profile.stat().st_mode & 0o777 if profile.exists() else 0o644, 'automatic')
    if shutil.which('fish'):
        profile = q.HOME/'.config/fish/conf.d/skillq.fish'
        script = f'{LAUNCHER_MARKER}\nfish_add_path --path --move "{path}"\n'
        if profile.is_symlink() or (profile.exists() and LAUNCHER_MARKER not in profile.read_text()):
            raise ValueError(f'Unrelated Fish configuration exists: {profile}')
        if not profile.is_file() or profile.read_text() != script:
            write(profile, script.encode(), 0o644, 'automatic')
    return installed


def configure_instructions(write):
    for harness, relative in INSTRUCTION_FILES.items():
        path = q.HOME/relative
        if not shutil.which(harness) and not path.exists():
            continue
        # Leave user-managed config symlinks alone.
        if path.is_symlink():
            continue
        current = path.read_text() if path.exists() else ''
        if 'skillq search' in current or MARKER in current:
            continue
        separator = '' if not current else '\n' if current.endswith('\n') else '\n\n'
        updated = current+separator+MARKER+'\n\n'+INSTRUCTION+'\n'
        write(path, updated.encode(), path.stat().st_mode & 0o777 if path.exists() else 0o644)


def dispatch(command, args):
    if command == 'refresh-project':
        from automatic import npx_main
        return npx_main(['skills', 'experimental_install', '--force', *args], allow_unconfigured=True)
    installer_command = {'install': 'add', 'update': 'update', 'check-updates': 'check'}.get(command)
    if installer_command:
        # Use the managed wrapper even if a shell cached the original npx.
        from automatic import npx_main
        return npx_main(['skills', installer_command, *args], allow_unconfigured=True)

    if not args or args[0] in ('-h', '--help'):
        print('Usage: skillq run <codex|claude|pi|opencode|fx|openclaw|hermes|paperclip> [arguments]')
        return 0
    harness, *arguments = args
    if harness not in ('codex', 'claude', 'pi', 'opencode', 'fx', 'openclaw', 'hermes', 'paperclip'):
        raise ValueError(f'unknown harness: {harness}')
    executable = native_executable(harness)
    if not executable:
        raise ValueError(f'harness not installed: {harness}')
    env = os.environ.copy()
    branded = env.get('KIBISIS_CLI') == str(q.HOME.resolve()/'.local/bin/kib')
    instructions_text = INSTRUCTION.replace('skillq', 'kib') if branded else INSTRUCTION
    if (env.get('SKILLQ_NATIVE_SKILLS') == '1'
        or arguments and arguments[0] in MAINTENANCE.get(harness, ())):
        os.execve(executable, [executable, *arguments], env)
    if harness == 'pi':
        arguments = ['--no-skills', '--append-system-prompt', instructions_text, *arguments]
    elif harness == 'claude':
        arguments = ['--disable-slash-commands', '--append-system-prompt', instructions_text, *arguments]
    elif harness == 'fx':
        arguments = ['--context-limit', 'skill_catalog_bytes=0', *arguments]
    elif harness == 'opencode':
        # Limit this override to this launch. Preserve other tool permissions.
        overlay = json.loads(env.get('OPENCODE_CONFIG_CONTENT', '{}'))
        permissions = overlay.get('permission', {})
        if isinstance(permissions, str):
            permissions = {'*': permissions}
        permissions['skill'] = 'deny'
        overlay['permission'] = permissions
        instructions = overlay.setdefault('instructions', [])
        instruction_file = str(Path(__file__).resolve().with_name('KIBISIS.md' if branded else 'INSTRUCTIONS.md'))
        if instruction_file not in instructions:
            instructions.append(instruction_file)
        env['OPENCODE_CONFIG_CONTENT'] = json.dumps(overlay)
    os.execve(executable, [executable, *arguments], env)
