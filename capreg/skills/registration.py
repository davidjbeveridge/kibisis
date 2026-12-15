"""Event-driven skill registration; never runs discovered instructions."""
import json
import os
from pathlib import Path
import re
import tempfile
import skillq as q

# Exclude transient fetched/source copies and filesystem metadata. Codex's
# installed plugin cache is handled by its native root path, not custom aliases.
IGNORED_PARTS = {'node_modules','.npm','.cache','.git','.Trash','__pycache__',
                 '.venv','venv','.mypy_cache','.pytest_cache'}


def ignored(path):
    path=Path(path)
    parts=path.parts
    # Never materialize aliases or policies inside sealed application bundles
    # (e.g. Hermes Agent.app): writes there break code signatures and updates.
    try:
        resolved=path.resolve()
    except OSError:
        resolved=path
    if any(part.endswith('.app') for part in (*parts, *resolved.parts)):return True
    if any(part in IGNORED_PARTS for part in parts):return True
    if any(parts[i:i+2]==('Library','Caches') for i in range(len(parts)-1)):return True
    if any(part.startswith(('skill-install-','skillq-native-capture-')) for part in parts):return True
    temporary=Path(tempfile.gettempdir()).resolve()
    if path.is_relative_to(temporary) and any(p.startswith(('skills-','skills-download-')) for p in path.relative_to(temporary).parts):return True
    if path.is_relative_to(q.HOME/'.codex/memories'):return True
    if any(path.is_relative_to(q.HOME/'.codex'/name) for name in ('.tmp','backups','vendor_imports','.chatgpt-projects')):return True
    return False


def normalized(value):
    path=Path(value).expanduser().absolute()
    data=Path('/System/Volumes/Data')
    if path.is_relative_to(data):
        logical=Path('/')/path.relative_to(data)
        try:
            if logical.samefile(path):path=logical
        except OSError:pass
    return path


def native_root(path):
    """A standard native skill root, including a project outside HOME."""
    for parent in [path,*path.parents]:
        if parent.name=='skills' and parent.parent.name in ('.agents','.codex'):
            return parent
    return None


def project_for(path,config,cwd=None):
    # Configured home-level roots take precedence over nested layout.
    if path.is_relative_to(q.HOME/'.config/opencode'):
        return None
    # Standard directory layout is an unambiguous scope declaration.
    for parent in [path,*path.parents]:
        if parent.name=='skills' and parent.parent.name in ('.agents','.codex','.claude','.opencode','.pi','.fx','.openclaw','.hermes','.paperclip'):
            scope=parent.parent.parent
            return None if scope==q.HOME else scope
    workspace = q.HOME/'.openclaw/workspace'
    if path.is_relative_to(workspace):
        return workspace
    global_harnesses=['.pi/agent','.gemini','.claude/plugins']
    if any(path.is_relative_to(q.HOME/name) for name in global_harnesses):return None
    declared=set()
    codex=q.HOME/'.codex/config.toml'
    if codex.is_file():
        declared={Path(p).expanduser().resolve() for p in q.tomllib.loads(codex.read_text()).get('projects',{})}
    for parent in [path.parent,*path.parent.parents]:
        if parent in (q.HOME,q.HOME/'.codex',Path('/')):break
        if parent in declared or any((parent/p).exists() for p in ('.git','.hg','AGENTS.md','CLAUDE.md','.codex/config.toml','world-bible.md')):
            return parent
    if cwd and cwd not in (q.HOME,Path('/')) and path.is_relative_to(cwd):return cwd
    return None


def candidates(values):
    """Only explicit event paths and known roots; never scan an arbitrary tree."""
    for value in values:
        path=normalized(value)
        if path.name=='SKILL.md':path=path.parent
        if (path/'SKILL.md').is_file():
            yield path
        elif path.name=='skills' and path.parent.name in ('.agents','.codex','.claude','.opencode','.pi','.fx','.openclaw','.hermes','.paperclip'):
            yield from (p.parent for p in q.walk_skills(path))


def disabled(skill,project,config):
    excluded=list(config.get('exclude',[]))
    for file in [q.HOME/'.codex/config.toml', *([project/'.codex/config.toml'] if project else [])]:
        if file.is_file():
            for entry in q.tomllib.loads(file.read_text()).get('skills',{}).get('config',[]):
                if entry.get('enabled') is False:
                    path=Path(entry['path']).expanduser()
                    excluded.append(str(path if path.is_absolute() else file.parent/path))
    return any((p if p.name=='SKILL.md' else p/'SKILL.md').resolve()==skill.resolve()
               for value in excluded for p in [Path(value).expanduser()])


def register(values,config,cwd=None,reconcile_all=False):
    """Caller holds state_lock. Create aliases only for validated owned skills."""
    state=q.HOME/'.local/state/skill-directory'
    registry=state/'registrations.json'
    records=json.loads(registry.read_text()) if registry.is_file() else {}
    records={key:record for key,record in records.items()
             if not ignored(record.get('path',''))
             and not (record.get('project') and ignored(record['project']))}
    original=dict(records)
    entries=[];created=0;conflicts=0;policy_changes=0;new_changes=[]
    # Do not add aliases for skills already reached through a native global root.
    known=set()
    for root in config.get('roots',[])+config.get('plugin_roots',[]):
        if root['name']=='claude':continue
        known.update(p.parent.resolve() for p in q.walk_skills(Path(root['path']).expanduser()))
    for directory in sorted(set(candidates(values))):
        if ignored(directory):continue
        skill=directory/'SKILL.md'
        try:
            if skill.stat().st_uid!=os.getuid() or skill.stat().st_size>1024*1024:continue
            q.metadata(skill.read_text())
        except (OSError,UnicodeError,ValueError):continue
        real=directory.resolve()
        native=native_root(directory)
        # Plugin skills stay tied to enabled installed-plugin versions. Do not
        # globalize unpacked or disabled plugin copies.
        if directory.is_relative_to(q.HOME/'.codex/plugins/cache'):continue
        if native is not None or real in known:continue
        project=project_for(directory,config,cwd)
        if disabled(skill,project,config):continue
        destination=(project or q.HOME)/'.agents/skills'
        tag=q.hashlib.sha256(str(real).encode()).hexdigest()[:16]
        slug=re.sub('[^a-z0-9-]+','-',directory.name.lower()).strip('-')[:48] or 'skill'
        alias=destination/f'skillq-{slug}-{tag}'
        if alias.is_symlink():
            if alias.resolve()!=real:
                conflicts+=1;continue
        elif alias.exists():
            conflicts+=1;continue
        # Set the policy while the custom destination is still undiscoverable
        # natively. Never publish a new alias with default invocation enabled.
        metadata=directory/'agents/openai.yaml'
        original_yaml=metadata.read_text() if metadata.is_file() else ''
        try:updated=q.explicit_only_yaml(original_yaml)
        except ValueError:
            conflicts+=1;continue
        if updated!=original_yaml:
            q.write_policies([(metadata,updated)]);policy_changes+=1
        if not alias.is_symlink():
            destination.mkdir(parents=True,exist_ok=True)
            alias.symlink_to(real,target_is_directory=True)
            change={'path':str(alias),'before':None,'after':'link:'+str(real),'component':'registration'}
            new_changes.append(change)
            created+=1
        records[str(real)]={'path':str(real),'project':str(project) if project else None,'alias':str(alias)}
        source='project/registered' if project else 'registered'
        entries.append((source,alias))
    if new_changes:
        # Policy snapshots may have appended receipts; read the current ledger.
        manifest_path=state/'installation.json'
        manifest=json.loads(manifest_path.read_text()) if manifest_path.is_file() else {'version':1,'changes':[]}
        tracked={c['path'] for c in manifest['changes']}
        manifest['changes'].extend(c for c in new_changes if c['path'] not in tracked)
        q.atomic_text(manifest_path,json.dumps(manifest,indent=2)+'\n',0o600)
    if records!=original:q.atomic_text(registry,json.dumps(records,indent=2)+'\n',0o600)
    # Reconcile known destinations after downtime without searching a disk.
    for record in records.values():
        if record['project'] and not reconcile_all:
            project=Path(record['project'])
            in_scope=cwd is not None and Path(cwd).is_relative_to(project)
            affected=any(normalized(value).is_relative_to(project) or Path(record['path']).is_relative_to(normalized(value)) for value in values)
            if not in_scope and not affected:continue
        alias=Path(record['alias'])
        if alias.is_symlink() and alias.resolve()==Path(record['path']) and (alias/'SKILL.md').is_file():
            entries.append(('project/registered' if record['project'] else 'registered',alias))
    return entries,created,conflicts,policy_changes
