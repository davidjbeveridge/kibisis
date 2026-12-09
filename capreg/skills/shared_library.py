"""Consolidate standalone global skills while keeping old installer paths valid."""
import hashlib
import json
import os
from pathlib import Path
import stat
import uuid

import skillq as q

# Only user installation roots. System skills, plugin/package caches and
# project roots have separate owners and update lifecycles.
LEGACY_ROOTS = (
    '.codex/skills', '.claude/skills', '.pi/agent/skills',
    '.config/opencode/skills', '.opencode/skills', '.fx/skills',
    '.openclaw/skills', '.hermes/skills', '.paperclip/skills',
)


def save(path, data):
    q.atomic_text(path, json.dumps(data, indent=2)+'\n', 0o600)


def fingerprint(directory):
    """Compare all files and modes. Skip trees with path-dependent links."""
    digest = hashlib.sha256()
    for path in [directory, *sorted(directory.rglob('*'))]:
        info = path.lstat()
        if info.st_uid != os.getuid() or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError('nonportable skill tree')
        digest.update(json.dumps([str(path.relative_to(directory)), info.st_mode]).encode())
        if path.is_file():
            with path.open('rb') as stream:
                digest.update(hashlib.file_digest(stream, 'sha256').digest())
    return digest.hexdigest()


def recover(receipt, pending):
    """Complete an interrupted rename/link, or discard a pre-rename intent."""
    if not pending.is_file():
        return
    entry = json.loads(pending.read_text())
    source = Path(entry['source'])
    target = Path(entry['target'])
    moved = Path(entry['backup']) if entry['backup'] else target
    if source.is_dir() and not source.is_symlink():
        if moved.exists() and not entry['backup']:
            raise ValueError(f'Consolidation recovery needs inspection: {source}')
        pending.unlink()
        return
    if not moved.is_dir() or not target.is_dir():
        raise ValueError(f'Consolidation recovery needs inspection: {source}')
    if not source.is_symlink():
        source.symlink_to(target, target_is_directory=True)
    if source.resolve() != target:
        raise ValueError(f'Consolidation link was replaced: {source}')
    if not receipt or receipt[-1] != entry:
        receipt.append(entry)


def consolidate(config, paths=(), scan_all=False):
    """Caller holds the Skillq state lock. Never scan arbitrary destinations."""
    from registration import disabled

    shared = q.HOME/'.agents/skills'
    if shared.is_symlink() or shared.parent.is_symlink():
        raise ValueError(f'Shared skill root must be a real directory: {shared}')
    roots = [q.HOME/name for name in LEGACY_ROOTS]
    selected = set()
    for root in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        candidates = {p for p in paths if p == root or p.is_relative_to(root)}
        if scan_all or root in candidates:
            selected.update(root.iterdir())
        else:
            selected.update(root/p.relative_to(root).parts[0] for p in candidates)
    state = q.HOME/'.local/state/skill-directory'
    journal = state/'consolidation.json'
    pending = state/'consolidation-pending.json'
    receipt = json.loads(journal.read_text()) if journal.is_file() else []
    if pending.is_file():
        recover(receipt, pending)
        save(journal, receipt)
        pending.unlink(missing_ok=True)
    counts = {'moved': 0, 'deduplicated': 0, 'variants': 0, 'skipped': 0}
    shared.mkdir(parents=True, exist_ok=True)
    known = {}
    if scan_all:
        selected.update(shared.iterdir())
    for source in sorted(selected, key=lambda path: (path.parent != shared, str(path))):
        skill = source/'SKILL.md'
        if source.name.startswith('.') or source.is_symlink() or not skill.is_file():
            continue
        try:
            if disabled(skill, None, config):
                counts['skipped'] += 1
                continue
            name = q.metadata(skill.read_text())['name']
            digest = fingerprint(source)
        except (OSError, ValueError):
            counts['skipped'] += 1
            continue
        if source.parent == shared and digest not in known:
            known[digest] = source
            continue
        target = known.get(digest, shared/source.name)
        # Preserve same-name variants, including different bundled resources.
        # Compare the actual canonical folder even when an installer created a
        # shared link pointing back at this legacy copy.
        backup = None
        variant = target.name != source.name and digest not in known
        while target.exists() or target.is_symlink():
            try:
                identical = not target.is_symlink() and fingerprint(target) == digest
            except (OSError, ValueError):
                identical = False
            if identical:
                backup = state/'.cache/consolidation'/uuid.uuid4().hex/source.name
                backup.parent.mkdir(parents=True, mode=0o700)
                break
            variant = True
            base = source.name+'--'+digest[:12]
            target = shared/(base if target.name == source.name else base+'-'+uuid.uuid4().hex[:8])
        if not backup:
            # Ensure native scanning can't expose the new copy before policy
            # has been applied. The body and all resources remain unchanged.
            try:
                q.write_policies(q.policy_updates(
                    [{'name': name, 'source': 'agents', 'path': str(skill)}],
                    {**config, 'plugin_roots': []},
                ))
            except ValueError:
                counts['skipped'] += 1
                continue
        entry = {'source': str(source), 'target': str(target),
                 'backup': str(backup) if backup else None}
        save(pending, entry)
        try:
            source.rename(backup or target)
        except OSError:
            pending.unlink()
            counts['skipped'] += 1
            continue
        recover(receipt, pending)
        save(journal, receipt)
        pending.unlink()
        if not backup and scan_all:
            known[fingerprint(target)] = target
        counts['deduplicated' if backup else 'moved'] += 1
        counts['variants'] += variant and not backup
    return counts
