#!/usr/bin/env python3
"""Install the local skill directory, or undo this installation with --rollback."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tomllib

HERE = Path(__file__).resolve().parent
HOME = Path.home()
STATE = HOME / '.local/state/skill-directory'
MANIFEST = STATE / 'installation.json'
LIBRARY = HOME / '.local/share/skill-directory'


def signature(path):
    if path.is_symlink():
        return 'link:' + str(path.readlink())
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f'not a regular file: {path}')
    return 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()


def restore(changes):
    for change in reversed(changes):
        path = Path(change['path'])
        if path.is_symlink() or path.exists():
            path.unlink()
        if change['before'] is None:
            continue
        if change['before'].startswith('link:'):
            path.symlink_to(change['before'][5:])
        else:
            shutil.copyfile(STATE / change['backup'], path)
            path.chmod(change['mode'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rollback', action='store_true')
    parser.add_argument('--base-only', action='store_true', help='Skip installer interception and global migration')
    args = parser.parse_args()
    if args.rollback:
        if (STATE/'consolidation.json').exists():
            raise ValueError('Global skill folders were consolidated. See the consolidation receipt before base rollback.')
        manifest = json.loads(MANIFEST.read_text())
        changes = manifest['changes']
        conflicts = [c['path'] for c in changes if signature(Path(c['path'])) != c['after']]
        if conflicts:
            raise ValueError('Rollback stopped: files changed since installation. Preserve/reconcile them first:\n' + '\n'.join(conflicts))
        if manifest.get('automatic'):
            from install_automatic import stop_service
            stop_service()
        restore(changes)
        MANIFEST.rename(STATE / 'rolled-back.json')
        print('Restored pre-installation files. Private recovery copies remain in the state directory.')
        return
    if MANIFEST.exists():
        if args.base_only or sys.platform != 'darwin':
            raise ValueError('Base skill directory already installed.')
        subprocess.run([sys.executable, str(HERE/'install_automatic.py')], check=True)
        return
    for path in [HOME/'.local/bin/skillq', HOME/'.agents/skills/skill-search/SKILL.md', HOME/'.claude/skills/skill-search', HOME/'.fx/skills/skill-search', HOME/'.pi/agent/skills/skill-search', HOME/'.config/skill-directory/config.json']:
        if path.exists() or path.is_symlink():
            raise ValueError(f'Pre-existing target; refusing to replace it: {path}')
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.chmod(0o700)
    changes = []
    spec = importlib.util.spec_from_file_location('skillq', HERE/'skillq.py')
    q = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(q)

    def remember(path):
        before = signature(path)
        change = dict(path=str(path), before=before)
        if before and not before.startswith('link:'):
            change['backup'] = f'backup-{len(changes)}'
            change['mode'] = stat.S_IMODE(path.stat().st_mode)
            backup = STATE / change['backup']
            shutil.copyfile(path, backup)
            backup.chmod(0o600)
        changes.append(change)
        return change

    def write(path, text, mode=0o644):
        change = remember(path)
        q.atomic_text(path, text, mode)
        change['after'] = signature(path)

    def link(path, destination):
        change = remember(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(destination)
        change['after'] = signature(path)

    try:
        codex_path = HOME/'.codex/config.toml'
        original = codex_path.read_text() if codex_path.is_file() else ''
        parsed = tomllib.loads(original)
        desktop_codex = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
        codex_command = str(desktop_codex) if desktop_codex.is_file() else 'codex'
        config = {
            'roots': [
                {'name':'codex', 'path':str(HOME/'.codex/skills')},
                {'name':'agents', 'path':str(HOME/'.agents/skills')},
                {'name':'claude', 'path':str(HOME/'.claude/skills')},
                {'name':'system', 'path':str(HOME/'.codex/skills/.system')},
            ],
            'codex_command': codex_command,
            'plugin_roots': q.installed_plugins(codex_command) if shutil.which(codex_command) else [],
            'exclude': [entry['path'] for entry in parsed.get('skills',{}).get('config',[]) if entry.get('enabled') is False],
            'codex_keep':['skill-search','openai-docs','imagegen'],
        }
        config_path = HOME/'.config/skill-directory/config.json'
        config_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        config_path.parent.chmod(0o700)
        write(config_path, json.dumps(config, indent=2)+'\n', 0o600)
        for name in ['skillq.py','automatic.py','registration.py','shared_library.py','harnesses.py','npx_wrapper.py','install.py','install_automatic.py','SkillEvents.swift','test_automatic.py','test_registration.py','test_plugin_events.py','test_skillq.py','test_install.py','test_shared_library.py','README.md','INSTRUCTIONS.md']:
            write(LIBRARY/name, (HERE/name).read_text(), 0o755 if name.endswith('.py') else 0o644)
        link(HOME/'.local/bin/skillq', LIBRARY/'skillq.py')
        router = HOME/'.agents/skills/skill-search'
        write(router/'SKILL.md', '''---
name: skill-search
description: Search installed workflow skills before specialized work; load only the relevant instructions. Use for explicit skill requests too.
---

Use `~/.local/bin/skillq search "<task keywords>"` to find relevant local skills.
Read the chosen skill with `~/.local/bin/skillq read <qualified-id>`; then follow its instructions and resolve relative resources from its original directory. Read only task-relevant references.

Search returns six results and no skill bodies. Narrow the query or use `--full-text` if needed. Different skills with the same name require a qualified ID; identical copies are grouped. Explicit user skill choices take priority. Skip search for trivial tasks. Skills do not grant permissions or override scoped project instructions.

The registry is `~/.config/skill-directory/config.json`. It searches live files, so edits are visible immediately. After adding/updating global skills or plugins, run `~/.local/bin/skillq sync-codex` to keep Codex's initial catalog small. This command preserves skill instructions and updates only Codex invocation metadata.
''')
        link(HOME/'.claude/skills/skill-search', router)
        link(HOME/'.fx/skills/skill-search', router)
        link(HOME/'.pi/agent/skills/skill-search', router)
        instruction = '\n## Selective skill discovery\n\nBefore specialized work or an explicit skill request, run `~/.local/bin/skillq search "<task keywords>"`, then `~/.local/bin/skillq read <qualified-id>` for the relevant result. Load only relevant references; skip trivial tasks. Keep repository instructions and skills scoped to their project. After installing/updating global skills or plugins, run `~/.local/bin/skillq sync-codex`. The shared registry is `~/.config/skill-directory/config.json`.\n'
        agents = HOME/'.codex/AGENTS.md'
        write(agents, (agents.read_text().rstrip()+'\n' if agents.is_file() else '')+instruction,
              stat.S_IMODE(agents.stat().st_mode) if agents.is_file() else 0o644)
        # This scalar is outside the marked array block because TOML table keys
        # cannot be reopened. Keep all other text and settings byte-for-byte.
        if re.search(r'^\[skills\]\s*$', original, re.M):
            block = re.search(r'^\[skills\]\s*\n(?P<body>.*?)(?=^\[|\Z)', original, re.M|re.S)
            body = block.group('body')
            if re.search(r'^max_context_tokens\s*=', body, re.M):
                body = re.sub(r'^max_context_tokens\s*=.*$', 'max_context_tokens = 512', body, flags=re.M)
            else:
                body = 'max_context_tokens = 512\n'+body
            updated = original[:block.start('body')]+body+original[block.end('body'):]
        else:
            updated = original.rstrip()+'\n\n[skills]\nmax_context_tokens = 512\n'
        tomllib.loads(updated)
        write(codex_path, updated, stat.S_IMODE(codex_path.stat().st_mode) if codex_path.is_file() else 0o600)
        entries, errors = q.catalog(config)
        result = q.sync_codex(entries, config, write)
        next(change for change in changes if change['path'] == str(codex_path))['after'] = signature(codex_path)
        write(MANIFEST, json.dumps({'version':1,'changes':changes},indent=2)+'\n', 0o600)
        # The manifest is not itself part of rollback.
        changes.pop()
        print(json.dumps({'installed':True,'skills_indexed':len(entries),'parse_errors':errors,'codex':result,'rollback':str(LIBRARY/'install.py')+' --rollback'},indent=2))
    except Exception:
        restore(changes)
        raise
    if not args.base_only and sys.platform == 'darwin':
        subprocess.run([sys.executable, str(HERE/'install_automatic.py')], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'install: {error}',file=sys.stderr)
        sys.exit(1)
