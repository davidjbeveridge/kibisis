"""Rank only the current profile's exposed capabilities; never expand exposure."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from .core import RegistryError
from .importers import checked_path
from .operations import read_skill
from .skills import skillq as engine


def _descriptions(caps):
    """Use live skill frontmatter locally; never return bodies or raw paths."""
    metadata = {}
    groups = defaultdict(list)
    for ident, entry in caps.items():
        if entry['kind'] != 'skill':
            continue
        locator = entry.get('locator', '')
        if locator.startswith('file:'):
            try:
                metadata[ident] = engine.metadata(read_skill(entry)['body'])
            except (OSError, ValueError, TypeError, KeyError):
                continue
        elif locator.startswith('skillq:') and entry.get('skillqContract'):
            groups[entry['skillqContract']].append((ident, locator[7:]))
    for contract_file, rows in groups.items():
        try:
            # Do not invoke legacy external programs during discovery.
            from .bundled_skillq import BundledSkillqAdapter
            contract = json.loads(checked_path(contract_file).read_text())
            if not isinstance(contract, dict) or contract.get('adapter') != 'skillq-bundled':
                continue
            adapter = BundledSkillqAdapter(contract)
            descriptions = adapter.descriptions({locator for _, locator in rows})
            for ident, locator in rows:
                if locator in descriptions:
                    name, description = descriptions[locator]
                    metadata[ident] = {'name': name, 'description': description}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            # A missing or stale local index does not prevent metadata discovery
            # for other already-exposed capabilities.
            continue
    return metadata


def search_exposed(caps, query='', limit=None):
    if not isinstance(query, str) or len(query) > 200 or '\x00' in query:
        raise RegistryError('invalid search query')
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 30):
        raise RegistryError('search limit must be an integer from 1 to 30')
    query = query.strip()
    if not query:
        # Preserve the explicit inventory behavior for backward compatibility.
        ids = sorted(caps)
    else:
        # Never inspect the unexposed registry. These candidates are derived
        # from the same profile/approval filter used by skill_read and dispatch.
        descriptions = _descriptions(caps)
        candidates = []
        for ident, entry in sorted(caps.items()):
            meta = descriptions.get(ident, {})
            # Only nonsecret metadata; not arguments, URLs, credential refs,
            # resource paths, instruction bodies, or live upstream tool schemas.
            name = meta.get('name', ident)
            fields = [ident, entry['title'], entry['kind'], meta.get('description', '')]
            fields.extend(entry.get('tags', []))
            fields.extend(entry.get('tools', []))
            fields.extend(entry.get('operations', {}).keys())
            candidates.append({'id': ident, 'name': name, 'description': ' '.join(fields),
                               'path': 'capability/' + ident, 'source': 'capability',
                               'sha256': hashlib.sha256(ident.encode()).hexdigest()})
        ids = [row['id'] for row in engine.ranked(candidates, query)]
        # Keep legacy substring search for partial names/IDs and punctuation.
        existing = set(ids)
        ids.extend(ident for ident, entry in sorted(caps.items())
                   if ident not in existing and query.casefold() in (ident + ' ' + entry['title']).casefold())
        if limit is None:
            limit = 6
    if limit is not None:
        ids = ids[:limit]
    return {'capabilities': [{'id': ident, 'kind': caps[ident]['kind'], 'title': caps[ident]['title']}
                             for ident in ids]}
