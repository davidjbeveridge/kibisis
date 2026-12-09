"""Adopt already-installed skills in place; never move, enable, or rewrite them."""
import hashlib
import json
import os
from pathlib import Path
import tomllib

from .core import RegistryError, canonical
from .importers import checked_path
from .managed import local_path
from .skills import skillq as engine

# Scope is explicit. Do not crawl arbitrary projects, plugin caches or system roots.
NATIVE_ROOTS = (
    ('codex', '.codex/skills'), ('agents', '.agents/skills'),
    ('claude', '.claude/skills'), ('pi', '.pi/agent/skills'),
    ('opencode', '.config/opencode/skills'), ('opencode-legacy', '.opencode/skills'),
    ('fx', '.fx/skills'), ('openclaw', '.openclaw/skills'),
    ('hermes', '.hermes/skills'), ('paperclip', '.paperclip/skills'),
    ('antigravity-cli', '.gemini/antigravity-cli/skills'),
    ('antigravity', '.gemini/config/skills'), ('gemini', '.gemini/skills'),
    ('cursor', '.cursor/skills'),
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read_json(path):
    path = checked_path(path)
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise RegistryError('missing or oversized local migration input')
    raw = path.read_bytes()
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise RegistryError('expected local JSON object')
    return doc, _sha(raw)


def _private_write(path, doc):
    path = local_path(path)
    if not path.parent.is_dir():
        raise RegistryError('create private output parent explicitly')
    with open(path, 'x', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(canonical(doc))
    return {'path': str(path), 'sha256': _sha(path.read_bytes())}


def _disabled(home, project):
    paths = [home / '.codex/config.toml']
    if project != home:
        paths.append(project / '.codex/config.toml')
    excludes, digests = set(), {}
    for path in paths:
        if not path.exists():
            continue
        raw = path.read_bytes()
        if len(raw) > 2_000_000:
            raise RegistryError('native configuration too large')
        digests[str(path)] = _sha(raw)
        for entry in tomllib.loads(raw.decode()).get('skills', {}).get('config', []):
            if entry.get('enabled') is False:
                value = Path(entry['path']).expanduser()
                if not value.is_absolute():
                    value = path.parent / value
                excludes.add(str(value.resolve()))
    return excludes, digests


def _plan(legacy_config=None, project=None, include_native=False):
    home = engine.HOME.resolve()
    scope = Path(project).expanduser().resolve(strict=True) if project else home
    if not scope.is_dir():
        raise RegistryError('project scope must be a directory')
    existing = Path(legacy_config).expanduser() if legacy_config else home / '.config/skill-directory/config.json'
    existing = existing.absolute()
    if legacy_config or existing.exists():
        config, source_hash = _read_json(existing)
        if not isinstance(config.get('roots'), list) or not isinstance(config.get('exclude', []), list):
            raise RegistryError('legacy Skillq config is invalid')
    else:
        config = {'roots': [], 'plugin_roots': [], 'exclude': [],
                  'codex_keep': ['skill-search', 'openai-docs', 'imagegen'],
                  'codex_command': 'codex'}
        source_hash = None
    # Never turn on consolidation as part of adoption; preserve a pre-existing
    # setting for the user's separately managed installer and watcher.
    candidates = [{'name': name, 'path': str(home / relative)}
                  for name, relative in NATIVE_ROOTS if (home / relative).is_dir()]
    if source_hash is None or include_native:
        known = {str(Path(r['path']).expanduser().resolve()) for r in config['roots']}
        names = {r['name'] for r in config['roots']}
        for root in candidates:
            real = str(Path(root['path']).resolve())
            if real not in known and root['name'] not in names:
                config['roots'].append(root)
                known.add(real)
                names.add(root['name'])
    excludes, native_hashes = _disabled(home, scope)
    config['exclude'] = sorted(set(config.get('exclude', [])) | excludes)
    entries, errors = engine.catalog(config, cwd=scope)
    by_name = {}
    for entry in entries:
        by_name.setdefault(entry['name'].casefold(), []).append(entry)
    broken = set()
    for _, root in engine.sources(config, cwd=scope):
        if root.is_dir():
            for child in root.iterdir():
                if child.is_symlink() and not child.exists():
                    broken.add(str(child))
        elif root.is_symlink():
            broken.add(str(root))
    return {'schemaVersion': 1, 'home': str(home), 'legacyConfig': str(existing),
            'legacyConfigSha256': source_hash, 'project': str(scope),
            'includeNative': bool(include_native), 'nativeConfigHashes': native_hashes,
            'configuration': config,
            'skills': [{'id': e['id'], 'name': e['name'], 'path': e['path'],
                        'sha256': e['sha256']} for e in entries],
            'unreadable': [{'path': e['path']} for e in errors],
            'brokenLinks': sorted(broken),
            'sameNameVariants': sorted(name for name, rows in by_name.items()
                                       if len({row['sha256'] for row in rows}) > 1),
            'otherNativeRoots': [r for r in candidates if str(Path(r['path']).resolve())
                not in {str(Path(x['path']).expanduser().resolve()) for x in config['roots']}],
            'nativeConfigurationChanged': False, 'activationGranted': False}


def plan_legacy(out, legacy_config=None, project=None, include_native=False):
    plan = _plan(legacy_config, project, include_native)
    output = _private_write(out, plan)
    return {'plan': output['path'], 'sha256': output['sha256'],
            'skills': len(plan['skills']), 'unreadable': len(plan['unreadable']),
            'brokenLinks': len(plan['brokenLinks']),
            'sameNameVariants': len(plan['sameNameVariants']),
            'otherNativeRoots': len(plan['otherNativeRoots']), 'nativeChanged': False}


def adopt_legacy(plan, expected, out):
    reviewed, digest = _read_json(plan)
    if digest != expected or reviewed.get('schemaVersion') != 1 or reviewed.get('home') != str(engine.HOME.resolve()):
        raise RegistryError('review exact same-machine migration plan first')
    # Recompute rather than trust plan-supplied roots or executable settings.
    config_path = reviewed['legacyConfig'] if reviewed['legacyConfigSha256'] is not None else None
    fresh = _plan(config_path, reviewed['project'], reviewed['includeNative'])
    if fresh != reviewed:
        raise RegistryError('legacy inventory/configuration changed; regenerate plan')
    output = _private_write(out, reviewed['configuration'])
    return {'config': output['path'], 'sha256': output['sha256'],
            'scope': reviewed['project'], 'skills': len(reviewed['skills']),
            'unreadable': len(reviewed['unreadable']), 'brokenLinks': len(reviewed['brokenLinks']),
            'nativeChanged': False, 'moved': 0, 'activated': False}
