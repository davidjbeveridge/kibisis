#!/usr/bin/env python3
"""Search installed Agent Skills without injecting their catalog into a prompt.
Python 3.11+, standard library only. No network, model calls, or skill execution.
"""
import argparse
import collections
import hashlib
import fcntl
import contextlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import time
import sys
import tempfile
import tomllib

HOME = Path.home()
CONFIG = Path(os.environ.get('SKILLQ_CONFIG', HOME / '.config/skill-directory/config.json'))
_LOCK_DEPTH = 0
STOP = set('a an and are as at be by can could do for from help i in is it me my of on or our please that the this to use want we with you your'.split())


def scalar(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1].replace('\\"', '"')
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def metadata(text):
    """Read only YAML name/description scalars; never interpret instruction data."""
    lines = text.lstrip('\ufeff').splitlines()
    if not lines or lines[0].strip() != '---':
        raise ValueError('missing YAML frontmatter')
    try:
        end = lines.index('---', 1)
    except ValueError:
        raise ValueError('unterminated YAML frontmatter') from None
    data = {}
    for i in range(1, end):
        match = re.match(r'^(name|description):\s*(.*)$', lines[i])
        if not match:
            continue
        key, value = match.groups()
        continuation = []
        j = i + 1
        while j < end and (not lines[j].strip() or lines[j][0].isspace()):
            continuation.append(lines[j].strip())
            j += 1
        if value in ('>', '>-', '>+', '|', '|-', '|+', ''):
            value = ' '.join(continuation)
        elif continuation:
            value += ' ' + ' '.join(continuation)
        data[key] = scalar(value)
    if not data.get('name') or not data.get('description'):
        raise ValueError('missing name or description')
    data['description'] = ' '.join(data['description'].split())
    return data


def settings():
    if not CONFIG.is_file():
        raise ValueError(f'configuration missing: {CONFIG}')
    return json.loads(CONFIG.read_text())


def in_app_bundle(path):
    """True when path (or its symlink target) lives inside a sealed .app bundle."""
    path = Path(path)
    if any(part.endswith('.app') for part in path.parts):
        return True
    try:
        return any(part.endswith('.app') for part in path.resolve().parts)
    except OSError:
        return False


def walk_skills(root):
    """Follow folder symlinks; stop at a skill; skip backup/cache trees and cycles."""
    pending, seen = [root], set()
    while pending:
        path = pending.pop()
        try:
            real = path.resolve(strict=True)
            if real in seen:
                continue
            seen.add(real)
            if in_app_bundle(real):
                continue
            if path.is_file():
                if path.name == 'SKILL.md':
                    yield path
                continue
            skill = path / 'SKILL.md'
            if skill.is_file():
                yield skill
                continue
            pending.extend(sorted((p for p in path.iterdir() if p.is_dir() and not p.name.startswith('.') and p.name not in ('node_modules', '__pycache__', 'references', 'assets', 'scripts', 'agents')), reverse=True))
        except (OSError, RuntimeError):
            continue


def installed_plugins(command='codex'):
    """Read the installed-plugin snapshot from local Codex; never run a model."""
    if not isinstance(command, str) or not command:
        raise ValueError('codex_command must be one executable name or path')
    proc = subprocess.Popen([command, 'app-server', '--listen', 'stdio://'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0)
    pending = b''
    def call(identifier, method, params):
        nonlocal pending
        payload = json.dumps({'id': identifier, 'method': method, 'params': params}).encode() + b'\n'
        proc.stdin.write(payload)
        deadline = time.monotonic() + 30
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    response = json.loads(line)
                    if response.get('id') == identifier:
                        if 'error' in response:
                            raise ValueError('Codex plugin discovery failed')
                        return response['result']
                if not selector.select(max(0, deadline-time.monotonic())):
                    break
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
        raise ValueError('Timed out reading local Codex plugin snapshot')
    try:
        call(1, 'initialize', {'clientInfo': {'name': 'skill-directory', 'version': '1.0.0'},
                               'capabilities': {'experimentalApi': True}})
        proc.stdin.write(b'{"method":"initialized"}\n')
        snapshot = call(2, 'plugin/installed', {})
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdin.close()
        proc.stdout.close()
    if snapshot.get('marketplaceLoadErrors'):
        raise ValueError('Codex reports marketplace load errors; preserve the existing plugin registry')
    roots = []
    cache = HOME / '.codex/plugins/cache'
    for marketplace in snapshot.get('marketplaces', []):
        for plugin in marketplace.get('plugins', []):
            if not (plugin.get('installed') and plugin.get('enabled')):
                continue
            version = plugin.get('version') or plugin.get('localVersion')
            package = cache / marketplace['name'] / plugin['name']
            candidates = []
            cached = []
            source = plugin.get('source', {})
            local = Path(source['path'])/'skills' if source.get('type')=='local' and source.get('path') else None
            # The enabled snapshot's live local source is authoritative. A
            # same-version cache can be a stale mirror of that working source.
            if version and (package / version / 'skills').is_dir():
                cached = [package / version / 'skills']
            elif package.is_dir():
                for candidate in sorted(package.iterdir()):
                    manifest = candidate / '.codex-plugin/plugin.json'
                    if not (manifest.is_file() and (candidate / 'skills').is_dir()):
                        continue
                    try:
                        actual = json.loads(manifest.read_text()).get('version')
                    except (OSError, ValueError):
                        continue
                    if actual == version:
                        cached.append(candidate / 'skills')
            candidates = [local] if local is not None and local.is_dir() else cached
            # Remote packages use the exact installed version. Never revive
            # another cached version or a disabled plugin.
            for candidate in candidates:
                root={'name': f"plugin/{marketplace['name']}/{plugin['name']}",'path':str(candidate)}
                mirrors=[str(path) for path in cached if path.resolve()!=candidate.resolve()]
                if mirrors:root['policy_paths']=mirrors
                roots.append(root)
    return roots


def project_sources(cwd=None):
    """Only the current directory's ancestor scopes, stopping at a Git root."""
    here = Path(cwd or Path.cwd()).resolve()
    if any(part.endswith('.app') for part in here.parts):
        return []
    found = []
    for parent in [here, *here.parents]:
        if parent == HOME or parent == Path('/'):
            break
        tag = parent.name + '-' + hashlib.sha256(str(parent).encode()).hexdigest()[:8]
        for name in ['agents', 'codex', 'claude', 'opencode', 'pi', 'fx', 'openclaw', 'hermes', 'paperclip']:
            path = parent / ('.'+name) / 'skills'
            if path.is_dir():
                found.append((f'project/{tag}/{name}', path))
        if (parent / '.git').exists():
            break
    return found


def sources(config, cwd=None):
    return project_sources(cwd) + [(source['name'], Path(source['path']).expanduser())
            for source in config['roots'] + config.get('plugin_roots', [])]


def catalog(config=None, cwd=None, extra_roots=()):
    config = config or settings()
    excluded = set()
    for excluded_path in config.get('exclude', []):
        path = Path(excluded_path).expanduser()
        excluded.add(str((path if path.name == 'SKILL.md' else path / 'SKILL.md').resolve()))
    entries, errors, visited = [], [], set()
    for source, root in [*sources(config, cwd), *extra_roots]:
        for path in walk_skills(root):
            real = path.resolve()
            if str(real) in excluded or real in visited:
                continue
            visited.add(real)
            try:
                text = path.read_text(encoding='utf-8')
                meta = metadata(text)
                relative = path.parent.relative_to(root) if root.is_dir() else Path(path.parent.name)
                label = relative.as_posix() if relative != Path('.') else path.parent.name
                canonical = real if (config.get('shared_library')
                                     and not source.startswith('project/')
                                     and real.is_relative_to(HOME/'.agents/skills')) else path
                entries.append(dict(meta, id=f'{source}/{label}', source=source,
                                    path=str(canonical), sha256=hashlib.sha256(text.encode()).hexdigest()))
            except (OSError, UnicodeError, ValueError) as error:
                errors.append({'path': str(path), 'error': str(error)})
    return sorted(entries, key=lambda e: e['id']), errors


def tokens(text):
    result = []
    for word in re.findall(r'[a-z0-9]+', text.lower()):
        if word in STOP:
            continue
        if word in ('deploys', 'deploying', 'deployed', 'deployment', 'deployments'):
            word = 'deploy'
        elif word in ('creating', 'creates', 'created', 'creation'):
            word = 'create'
        elif word in ('building', 'builds', 'built'):
            word = 'build'
        elif len(word) > 4 and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
            word = word[:-1]
        result.append(word)
    return result


def ranked(entries, query, full_text=False):
    terms = tokens(query)
    if not terms:
        return []
    docs = []
    for entry in entries:
        text = entry['name'] + ' ' + entry['description']
        if full_text:
            text += ' ' + Path(entry['path']).read_text()
        docs.append(tokens(text))
    df = collections.Counter(term for doc in docs for term in set(doc))
    average = sum(map(len, docs)) / max(1, len(docs))
    results = []
    for entry, doc in zip(entries, docs):
        counts = collections.Counter(doc)
        score = 0.0
        matched = 0
        for term in set(terms):
            tf = counts[term]
            if tf:
                matched += 1
                idf = math.log(1 + (len(docs) - df[term] + .5) / (df[term] + .5))
                score += idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * len(doc) / max(1, average)))
                if term in tokens(entry['name']):
                    score += 3
        if matched:
            score *= matched / len(set(terms))
            if query.casefold() in (entry['name'].casefold(), Path(entry['path']).parent.name.casefold(), entry['id'].casefold()):
                score += 100
            if entry.get('source', '').startswith('project/'):
                score += 2
            results.append((score, entry))
    results.sort(key=lambda v: (-v[0], v[1]['id']))
    # Identical copies are one search result with all locations, never silently
    # conflate different instructions that happen to share a name.
    groups = {}
    for score, entry in results:
        key = (entry['name'].casefold(), entry['sha256'])
        if key in groups:
            groups[key]['copies'].append({'id': entry['id'], 'path': entry['path']})
        else:
            groups[key] = dict(entry, score=round(score, 3), copies=[])
    return list(groups.values())


def select(entries, identifier):
    matches = [e for e in entries if identifier in (e['id'], e['path'])]
    if not matches:
        matches = [e for e in entries if identifier.casefold() == e['name'].casefold() or identifier == Path(e['path']).parent.name]
    if not matches:
        raise ValueError(f'unknown skill: {identifier}')
    if len({e['sha256'] for e in matches}) > 1:
        raise ValueError('ambiguous skill; use a qualified id:\n' + '\n'.join(e['id'] for e in matches))
    return sorted(matches, key=lambda e: e['id'])[0]


def atomic_text(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        os.fchmod(fd, mode if mode is not None else (path.stat().st_mode & 0o777 if path.exists() else 0o600))
        with os.fdopen(fd, 'w') as out:
            out.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


@contextlib.contextmanager
def state_lock():
    """Serialize wrappers, hooks, watcher and manual sync without lost receipts."""
    global _LOCK_DEPTH
    if _LOCK_DEPTH:
        _LOCK_DEPTH += 1
        try:
            yield
        finally:
            _LOCK_DEPTH -= 1
        return
    state = HOME / '.local/state/skill-directory'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.chmod(0o700)
    fd = os.open(state/'state.lock', os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _LOCK_DEPTH = 1
        yield
    finally:
        _LOCK_DEPTH = 0
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def explicit_only_yaml(text):
    """Change only Codex's supported invocation policy."""
    matches = list(re.finditer(r'^policy:[ \t]*(?:#.*)?$', text, re.M))
    if re.search(r'^policy:', text, re.M) and not matches:
        raise ValueError('policy must be a YAML block mapping; refusing unfamiliar YAML')
    if len(matches) > 1:
        raise ValueError('duplicate policy mappings')
    if not matches:
        suffix = '\npolicy:\n  allow_implicit_invocation: false\n'
        if re.search(r'^\.\.\.[ \t]*$', text, re.M):
            return re.sub(r'^\.\.\.[ \t]*$', suffix.lstrip()+'...', text, count=1, flags=re.M)
        return text.rstrip() + suffix
    start = matches[0].end()
    following = re.search(r'^[^\s#][^\n]*', text[start:], re.M)
    end = start + following.start() if following else len(text)
    block = text[start:end]
    keys = list(re.finditer(r'^( +)allow_implicit_invocation:[ \t]*(true|false)([ \t]*(?:#.*)?)$', block, re.M))
    has_key = re.search(r'^ +allow_implicit_invocation:', block, re.M)
    if len(keys) > 1 or (has_key and not keys):
        raise ValueError('unfamiliar or duplicate invocation policy')
    if keys:
        match = keys[0]
        block = block[:match.start(2)] + 'false' + block[match.end(2):]
    else:
        block = '\n  allow_implicit_invocation: false' + block
    return text[:start] + block + text[end:]


def write_policies(updates, write_file=None):
    """Snapshot invocation metadata before applying any prepared changes."""
    if write_file:
        for path, text in updates:
            write_file(path, text, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        return
    if not updates:
        return
    state = HOME / '.local/state/skill-directory'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.chmod(0o700)
    manifest_path = state / 'installation.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {'version':1, 'changes':[]}
    tracked = {change['path']:change for change in manifest['changes']}
    for path, text in updates:
        if path.is_symlink():
            raise ValueError(f'refusing to replace symlinked invocation metadata: {path}')
        old = path.read_bytes() if path.exists() else None
        signature = 'sha256:'+hashlib.sha256(old).hexdigest() if old is not None else None
        after = 'sha256:'+hashlib.sha256(text.encode()).hexdigest()
        change = tracked.get(str(path))
        if change is None:
            change = {'path':str(path), 'before':signature}
            if old is not None:
                backup = 'policy-'+hashlib.sha256(str(path).encode()).hexdigest()+'.original'
                atomic_text(state / backup, old.decode(), 0o600)
                change.update(backup=backup, mode=path.stat().st_mode & 0o777)
            manifest['changes'].append(change)
            change['after'] = after
        elif change['after'] == signature:
            change['after'] = after
        # Keep a stale receipt after unrelated later edits, so strict rollback
        # refuses rather than silently discarding those edits.
    atomic_text(manifest_path, json.dumps(manifest, indent=2)+'\n', 0o600)
    for path, text in updates:
        atomic_text(path, text, path.stat().st_mode & 0o777 if path.exists() else 0o644)


def policy_updates(entries, config, inherited_paths=(), global_overrides=None):
    """Prepare explicit-only edits without changing any enablement setting."""
    keep = set(config.get('codex_keep', ['skill-search']))
    disabled = set()
    config_files = [HOME/'.codex/config.toml']
    for entry in entries:
        if entry['source'].startswith('project/') and not in_app_bundle(entry['path']):
            skill_path = Path(entry['path'])
            for parent in skill_path.parents:
                if parent.name in ('.agents', '.codex', '.claude', '.opencode'):
                    config_files.append(parent.parent/'.codex/config.toml')
                    break
    for config_file in set(config_files):
        if not config_file.is_file():
            continue
        overrides = (global_overrides if config_file == HOME/'.codex/config.toml' and global_overrides is not None
                     else tomllib.loads(config_file.read_text()).get('skills', {}).get('config', []))
        for override in overrides:
            if override.get('enabled') is False:
                path = Path(override['path']).expanduser()
                if not path.is_absolute():
                    path = config_file.parent / path
                disabled.add((path if path.name == 'SKILL.md' else path/'SKILL.md').resolve())
    paths = {Path(path) for path in inherited_paths if not in_app_bundle(path)}
    paths.update(Path(entry['path']) for entry in entries
                 if entry['source'] != 'claude' and not in_app_bundle(entry['path']))
    # Desktop context can read the installed cache even when skillq correctly
    # indexes an enabled plugin's live source. Repair both without adding a
    # second catalog entry or touching stale cached versions.
    for root in config.get('plugin_roots',[]):
        for mirror in root.get('policy_paths',[]):
            if in_app_bundle(mirror): continue
            paths.update(walk_skills(Path(mirror).expanduser()))
    retained = {Path(entry['path']).resolve() for entry in entries
                if entry['name'] in keep and not entry['source'].startswith('project/')
                and not Path(entry['path']).parent.name.startswith('skillq-')}
    for root in config.get('roots', []):
        for name in keep:
            skill = Path(root['path']).expanduser()/name/'SKILL.md'
            if skill.is_file():
                retained.add(skill.resolve())
    updates = []
    for skill in sorted(paths):
        if in_app_bundle(skill):
            continue
        if not skill.is_file() or skill.resolve() in retained or skill.resolve() in disabled:
            continue
        path = skill.parent/'agents/openai.yaml'
        original_yaml = path.read_text() if path.is_file() else ''
        try:
            updated_yaml = explicit_only_yaml(original_yaml)
        except ValueError as error:
            raise ValueError(f'{path}: {error}') from error
        if updated_yaml != original_yaml:
            updates.append((path, updated_yaml))
    return updates


def sync_codex(entries, config, write_file=None):
    """Keep native discovery enabled; make bulk skills explicit-only."""
    target = HOME / '.codex/config.toml'
    original = target.read_text()
    start, end = '# BEGIN skill-directory managed overrides', '# END skill-directory managed overrides'
    previous = re.search(re.escape(start) + r'\n.*?' + re.escape(end), original, flags=re.S)
    owned = tomllib.loads(previous.group(0)).get('skills', {}).get('config', []) if previous else []
    clean = re.sub(r'\n?' + re.escape(start) + r'\n.*?' + re.escape(end) + r'\n?', '\n', original, flags=re.S)
    baseline = tomllib.loads(clean)
    inherited = [entry['path'] for entry in owned if entry.get('enabled') is False]
    updates = policy_updates(entries, config, inherited,
                             global_overrides=baseline.get('skills', {}).get('config', []))
    write_policies(updates, write_file)
    lines = [start, '# Native skills stay enabled; explicit-only invocation is set in agents/openai.yaml.', end]
    updated = clean.rstrip() + '\n\n' + '\n'.join(lines) + '\n'
    tomllib.loads(updated)
    if updated != original:
        atomic_text(target, updated)
    return {'mode':'explicit-only', 'policy_updates':len(updates), 'disabled_overrides':0,
            'changed':updated != original or bool(updates)}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    search = sub.add_parser('search', help='Return a small ranked catalog, no skill bodies')
    search.add_argument('query', nargs='+')
    search.add_argument('--limit', type=int, default=6)
    search.add_argument('--json', action='store_true')
    search.add_argument('--full-text', action='store_true', help='Also search instruction bodies locally')
    read = sub.add_parser('read', help='Print one selected SKILL.md and its base directory')
    read.add_argument('id')
    for name, help_text in [('install', 'Install through the shared skills installer'),
                            ('update', 'Update from recorded skill install sources'),
                            ('refresh-project', 'Restore project skills from their lockfile, including local copies'),
                            ('check-updates', 'Check recorded skill install sources for updates'),
                            ('run', 'Launch a harness with selective skill discovery')]:
        command = sub.add_parser(name, help=help_text)
        if name == 'run':
            command.add_argument('harness')
        command.add_argument('arguments', nargs=argparse.REMAINDER)
    sub.add_parser('stats', help='Report indexed sources and errors without skill bodies')
    sub.add_parser('sync-codex', help='Keep native skills selectable while omitting bulk skill metadata from startup')
    auto = sub.add_parser('auto-sync', help='Fast local policy sync used by installer wrappers, hooks and watcher')
    auto.add_argument('--hook', action='store_true')
    auto.add_argument('--source', choices=['manual','npx','hook','watcher'], default='manual')
    auto.add_argument('--cwd')
    auto.add_argument('--path', action='append', default=[])
    auto.add_argument('--refresh-plugins', action='store_true',help='Refresh native installed-plugin roots before local policy repair')
    # Pass all installer/launcher options through, even when they come first.
    if (len(sys.argv) > 1 and sys.argv[1] in ('install', 'update', 'refresh-project', 'check-updates', 'run')
            and sys.argv[2:] not in (['--help'], ['-h'])):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from harnesses import dispatch
        return dispatch(sys.argv[1], sys.argv[2:])
    args = parser.parse_args()
    if args.command == 'auto-sync':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from automatic import run_auto
        return run_auto(args)
    config = settings()
    if args.command == 'sync-codex':
        plugin_roots = installed_plugins(config.get('codex_command', 'codex'))
        with state_lock():
            config = settings()
            config['plugin_roots'] = plugin_roots
            atomic_text(CONFIG, json.dumps(config, indent=2)+'\n', 0o600)
            entries, errors = catalog(config)
            result = sync_codex(entries, config)
        print(json.dumps(result))
        return 0
    entries, errors = catalog(config)
    if args.command == 'search':
        if not 1 <= args.limit <= 30:
            parser.error('--limit must be between 1 and 30')
        result = ranked(entries, ' '.join(args.query), args.full_text)[:args.limit]
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            for entry in result:
                print(f"{entry['id']}\n  {entry['description'][:240]}\n  {entry['path']}")
                if entry['copies']:
                    print(f"  ({len(entry['copies'])} identical additional copies; --json shows paths)")
            if not result:
                print('No matches. Try different terms or --full-text.', file=sys.stderr)
        if errors:
            print(f'{len(errors)} malformed/unreadable skills; see skillq stats.', file=sys.stderr)
        return 0 if result else 1
    if args.command == 'read':
        entry = select(entries, args.id)
        print(f"Skill file: {entry['path']}\nResolve relative resources from: {Path(entry['path']).parent}\n")
        print(Path(entry['path']).read_text(), end='')
    elif args.command == 'stats':
        print(json.dumps({'skills': len(entries), 'unique_names': len({e['name'].casefold() for e in entries}),
                          'sources': dict(collections.Counter(e['source'] for e in entries)), 'errors': errors}, indent=2))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f'skillq: {error}', file=sys.stderr)
        sys.exit(2)
