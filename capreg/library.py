"""Adopt an existing provenance-pinned skill library into a machine overlay.

The manifest is a local review artifact, never an executable installer. Every
resource is checked before binding; catalog discovery alone grants no assignment.
"""
from copy import deepcopy
import json
from pathlib import Path
import re
import stat

from .core import RegistryError, canonical, merge, validate
from .managed import fingerprint, local_path, machine_state, readiness
from .operations import atomic_json, digest


def plan_library(doc, manifest, root, expected):
    manifest = Path(manifest).expanduser().resolve(); root = Path(root).expanduser().resolve()
    if digest(manifest) != expected:
        raise RegistryError('review exact installed-library provenance manifest first')
    source = json.loads(manifest.read_text())
    if source.get('schemaVersion') != 1 or not isinstance(source.get('records'),list):
        raise RegistryError('unsupported local migration provenance manifest')
    records = {r['name']:r for r in source['records']}
    rows = []; overlay = {'schemaVersion':1,'layer':'machine','capabilities':{}}
    for ident, entry in sorted(doc['capabilities'].items()):
        if entry['kind'] != 'skill' or not entry.get('locator','').startswith('skillq:agents/'):
            continue
        name = entry['locator'].removeprefix('skillq:agents/')
        record = records.get(name); reason = None; files = {}
        if not re.fullmatch('[A-Za-z0-9_-]+',name) or not record:
            reason = 'no reviewed existing-library provenance record'
        elif entry.get('omissions') or entry.get('enabled') is False or entry.get('availability') == 'missing':
            reason = 'entry disabled, missing or has unresolved import omissions'
        else:
            directory = root / name
            try:
                if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob('*')):
                    raise RegistryError('library links require separate review')
                actual = {str(p.relative_to(directory)) for p in directory.rglob('*') if p.is_file()}
                if actual != set(record['files']) or 'SKILL.md' not in actual:
                    raise RegistryError('library file set changed')
                for relative, sha in record['files'].items():
                    path = directory / relative
                    if (Path(relative).is_absolute() or '..' in Path(relative).parts or path.is_symlink()
                            or root not in path.resolve().parents or digest(path) != sha
                            or stat.S_IMODE(path.stat().st_mode) != record['modes'][relative]):
                        raise RegistryError('library artifact changed')
                    files[str(path)] = sha
            except (OSError,RegistryError,KeyError):
                reason = 'installed bytes, resources or modes differ from reviewed provenance; review upgrade first'
        row = {'id':ident,'baseSha256':fingerprint(entry),'blocked':reason,'files':files,
               'modes':{str(root/name/relative):mode for relative,mode in record['modes'].items()} if reason is None else {}}
        if reason is None:
            patch = {'locator':'file:'+str(root/name/'SKILL.md')}
            overlay['capabilities'][ident] = patch
            row['entry'] = merge(entry,patch)
        rows.append(row)
    validate(merge(doc,overlay),resolved=True)
    return {'schemaVersion':1,'sourceManifestSha256':expected,'root':str(root),
            'entries':rows,'overlay':overlay,'ready':sum(r['blocked'] is None for r in rows)}


def adopt_library(doc, plan_file, expected, state_path, overlay_path, clients, owner):
    from .managed import CLIENTS
    plan_file = Path(plan_file).expanduser().resolve()
    if digest(plan_file) != expected or not owner.strip() or not clients or not set(clients) <= set(CLIENTS):
        raise RegistryError('explicit reviewed plan, owner and clients required')
    plan = json.loads(plan_file.read_text()); target = local_path(overlay_path)
    if target.exists(): raise RegistryError('machine overlay destination already exists')
    state = machine_state(state_path); old = digest(state_path); adopted = []
    # Recompute all candidate data from the current desired catalog and source bytes.
    for row in plan['entries']:
        if row['blocked']: continue
        ident = row['id']; base = doc['capabilities'][ident]
        if fingerprint(base) != row['baseSha256']:
            raise RegistryError('desired metadata changed after plan review')
        entry = merge(base,plan['overlay']['capabilities'][ident])
        if entry != row['entry'] or entry.get('portability') != 'portable':
            raise RegistryError('unsupported library binding')
        if state['approvals'].get(ident,{}).get('owner',owner) != owner:
            raise RegistryError('existing approval belongs to another reviewed owner')
        receipt = {'entrySha256':fingerprint(entry),'files':row['files'],'clients':sorted(set(clients)),
                   'owner':owner,'provenanceSha256':fingerprint(entry['provenance']),
                   'method':'reviewed-existing-library-manifest','enabled':True}
        directory = Path(entry['locator'][5:]).parent
        receipt['trees'] = {str(directory):sorted(str(Path(p).relative_to(directory)) for p in row['files'])}
        receipt['modes'] = row['modes']
        if any(readiness(entry,receipt,client) is not None for client in clients):
            raise RegistryError('library changed since review')
        state['approvals'][ident] = receipt; adopted.append(ident)
    if not adopted: raise RegistryError('no reviewed installed skills to adopt')
    validate(merge(doc,plan['overlay']),resolved=True)
    target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # A ledger update alone cannot expose these bindings until the overlay is loaded.
    result = atomic_json(state_path,state,old)
    with target.open('x') as stream: stream.write(canonical(plan['overlay']))
    return {'adoptedSkills':len(adopted),'machineOverlay':str(target),'ledgerBackup':result.get('backup'),
            'globalCatalogEdits':False,'nativeClientEdits':False,'assignment':'only explicit approvedInstalled profiles'}
