"""Installer integration. Local policy edits only; never logs hook payloads."""
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import time
import skillq as q

MARKERS = ['/.agents/skills', '/.codex/skills', '/.claude/skills', '/.opencode/skills', '/.pi/skills', '/.fx/skills', '/.openclaw/skills', '/.hermes/skills', '/.paperclip/skills']
WATCHER_TIMEOUT_SECONDS = 20


def in_app_bundle(value):
    """True when path is inside a sealed macOS .app bundle (never write there)."""
    return any(part.endswith('.app') for part in Path(value).expanduser().absolute().parts)


def skill_root(value):
    text = str(Path(value).expanduser().absolute())
    if in_app_bundle(text):
        return None
    for marker in MARKERS:
        offset = text.find(marker)
        if offset >= 0 and (len(text) == offset+len(marker) or text[offset+len(marker)] == '/'):
            return Path(text[:offset+len(marker)])
    prefix = str(q.HOME/'.codex/plugins/cache')+'/'
    if text.startswith(prefix):
        match = re.search(r'/skills(?:/|$)', text[len(prefix):])
        if match:
            return Path(text[:len(prefix)+match.end()].rstrip('/'))
    return None


def project_directory(root):
    if root == q.HOME/'.config/opencode/skills':
        return None
    return root.parent.parent if '/'+root.parent.name+'/skills' in MARKERS else None


def hook_scope(payload):
    inputs = payload.get('tool_input') or {}
    if not isinstance(inputs, dict):
        inputs = {}
    cwd = inputs.get('workdir') or inputs.get('cwd') or payload.get('cwd') or str(Path.cwd())
    paths = []
    # The official installer reports exact completed destinations. Inspect only
    # that fixed prefix; never execute, persist or echo response contents.
    response = payload.get('tool_response')
    def inspect(value):
        if isinstance(value, str):
            for line in value.splitlines():
                match = re.match(r'^Installed [^\r\n]+ to (/[^\r\n]+)$', line)
                if match and Path(match.group(1)).is_dir():
                    paths.append(match.group(1))
        elif isinstance(value, dict):
            for key in ('stdout','output','text','content'):
                if key in value:
                    inspect(value[key])
        elif isinstance(value, list):
            for child in value:
                inspect(child)
    inspect(response)
    return str(cwd), paths


def auto_sync(cwd=None, paths=(), source='manual', refresh_plugins=False):
    cwd = Path(cwd or Path.cwd()).resolve()
    plugin_roots=None;plugin_error=False
    if refresh_plugins:
        try:
            # Native discovery can regenerate files. Never hold our state lock
            # while starting that process; ordinary skill installs skip it.
            plugin_roots=q.installed_plugins(q.settings().get('codex_command','codex'))
        except (OSError,ValueError):
            plugin_error=True
    with q.state_lock():
        config = q.settings()
        if plugin_roots is not None and plugin_roots!=config.get('plugin_roots',[]):
            config['plugin_roots']=plugin_roots
            q.atomic_text(q.CONFIG,json.dumps(config,indent=2)+'\n',0o600)
        from registration import register, ignored, normalized
        paths=[normalized(value) for value in paths if not in_app_bundle(value)]
        migration = {}
        if config.get('shared_library'):
            from shared_library import consolidate
            migration = consolidate(config, paths, scan_all=source in ('npx', 'manual') or not paths)
        registered,created,conflicts,registration_updates = register(paths,config,cwd,reconcile_all=source=='watcher' and not paths)
        roots = {root for value in paths if not ignored(value) and (root := skill_root(value)) is not None and not in_app_bundle(root) and root.is_dir()}
        roots.update(root for _,root in q.project_sources(cwd) if not in_app_bundle(root))
        state = q.HOME/'.local/state/skill-directory'
        projects_file = state/'projects.json'
        previous = json.loads(projects_file.read_text()) if projects_file.is_file() else []
        previous = [project for project in previous if not in_app_bundle(project)]
        if source=='watcher' and not paths:
            roots.update(root for project in previous for _,root in q.project_sources(Path(project)) if not in_app_bundle(root))
        extra = list(registered)
        projects = set()
        for root in sorted(roots):
            project = project_directory(root)
            if project is not None and project != q.HOME:
                projects.add(str(project.resolve()))
                tag = project.name+'-'+q.hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:8]
                name = f'project/{tag}/{root.parent.name[1:]}'
            else:
                name = 'global/discovered'
            extra.append((name,root))
        merged = sorted(set(previous)|projects)
        if merged != previous:
            q.atomic_text(projects_file,json.dumps(merged,indent=2)+'\n',0o600)
        entries, errors = q.catalog(config,cwd=cwd,extra_roots=extra)
        skipped = len(errors)
        try:
            updates = q.policy_updates(entries,config)
        except ValueError:
            # A partially copied or malformed skill must not prevent all other
            # installs from being optimized. Preserve unfamiliar metadata.
            updates = []
            individual=dict(config)
            individual['plugin_roots']=[dict(root,policy_paths=[]) for root in config.get('plugin_roots',[])]
            for entry in entries:
                try:
                    updates.extend(q.policy_updates([entry],individual))
                except ValueError:
                    skipped += 1
            for root in config.get('plugin_roots',[]):
                for mirror in root.get('policy_paths',[]):
                    for skill in q.walk_skills(Path(mirror)):
                        try:updates.extend(q.policy_updates([],individual,inherited_paths=[skill]))
                        except ValueError:skipped+=1
        q.write_policies(updates)
        update_count=len(updates)+registration_updates
        status_file = state/'automatic-status.json'
        status = json.loads(status_file.read_text()) if status_file.is_file() else {}
        now = time.time()
        # Receipt counts, timestamps and numeric results only: no paths,
        # commands, hook payloads, skill text or user content.
        if refresh_plugins or update_count or created or conflicts or skipped != status.get('skipped_skills',0) or now-status.get('checked_at',0)>30 or source not in status.get('sources',{}):
            sources = status.setdefault('sources',{})
            sources[source] = {'checked_at':now,'policy_updates':update_count}
            status.update(checked_at=now,last_source=source,policy_updates=update_count,skipped_skills=skipped,registrations_created=created,registration_conflicts=conflicts,plugin_refresh_requested=refresh_plugins,error='plugin_refresh_requires_attention' if plugin_error else 'metadata_requires_attention' if skipped or conflicts else None)
            q.atomic_text(status_file,json.dumps(status,indent=2)+'\n',0o600)
        return {'consolidation':migration,'policy_updates':update_count,'project_scopes':len(projects),'source':source,'skipped_skills':skipped,'registrations_created':created,'registration_conflicts':conflicts,'plugin_refresh_error':plugin_error}


def run_auto(args):
    previous_handler = None
    if args.source == 'watcher' and not args.hook:
        def deadline(signum, frame):
            # This is a dedicated CLI worker. A hard deadline also interrupts
            # reads whose callers intentionally catch ordinary I/O exceptions.
            os.write(2,b'skillq automatic sync timed out; worker lock released.\n')
            os._exit(124)
        previous_handler = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(WATCHER_TIMEOUT_SECONDS)
    try:
        cwd, paths = args.cwd, list(args.path)
        source = args.source
        if args.hook:
            payload = json.load(sys.stdin)
            cwd, inferred = hook_scope(payload)
            paths.extend(inferred)
            source = 'hook'
        result = auto_sync(cwd,paths,source,refresh_plugins=getattr(args,'refresh_plugins',False))
        if not args.hook and source == 'manual':
            print(json.dumps(result))
        return 2 if result['skipped_skills'] or result['registration_conflicts'] or result['plugin_refresh_error'] else 0
    except (OSError,ValueError) as error:
        if args.hook or args.source in ['watcher','npx']:
            print(f'skillq automatic policy update failed ({type(error).__name__}); run skillq auto-sync for details.',file=sys.stderr)
        else:
            print(f'skillq: {error}',file=sys.stderr)
        return 2
    finally:
        if previous_handler is not None:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)


def is_skills_install(args):
    # npx options preceding its command. Unknown forms still have the
    # filesystem watcher as a backstop, without changing unrelated npx calls.
    consume = False
    command = None
    command_index = None
    valued = {'-p','--package','--prefix','--cache','--registry','--userconfig','-w','--workspace','--node-options'}
    for index, token in enumerate(args):
        if consume:
            consume = False
            continue
        if token in valued:
            consume = True
            continue
        if token.startswith('-'):
            continue
        command, command_index = token,index
        break
    if not command or not re.match(r'^(skills(?:@[^/]+)?|add-skill(?:@[^/]+)?)$',command):
        return False
    following = args[command_index+1:]
    if following and following[0] == 'experimental_install' and '--dry-run' in following[1:]:
        return False
    return bool(following and following[0] in ['add','a','update','experimental_sync','experimental_install'])


def npx_main(argv=None, *, allow_unconfigured=False):
    args = list(sys.argv[1:] if argv is None else argv)
    config_file = q.HOME/'.config/skill-directory/automatic.json'
    if config_file.exists() or not allow_unconfigured:
        real = json.loads(config_file.read_text())['real_npx']
    else:
        real = shutil.which('npx')
    if not real:
        raise ValueError('npx executable unavailable')
    wrapper = Path(__file__).with_name('npx_wrapper.py')
    if Path(real).resolve() in {wrapper.resolve(), Path(sys.argv[0]).resolve()}:
        raise ValueError('npx wrapper recursion')
    if not is_skills_install(args) or (allow_unconfigured and not q.CONFIG.is_file()):
        os.execv(real,[real,*args])
    child = subprocess.Popen([real,*args])
    old_handlers = {}
    for signum in [signal.SIGINT,signal.SIGTERM]:
        old_handlers[signum] = signal.signal(signum,lambda sig,frame:child.send_signal(sig) if child.poll() is None else None)
    try:
        result = child.wait()
    finally:
        for signum,handler in old_handlers.items():
            signal.signal(signum,handler)
    # Also optimize any successfully copied skills from a partially failed run.
    try:
        receipt = auto_sync(source='npx')
        if receipt['skipped_skills'] or receipt['registration_conflicts']:
            print('Some skill metadata or registrations need repair; run skillq stats and skillq auto-sync in this project.',file=sys.stderr)
            if result == 0:
                return 70
    except (OSError,ValueError) as error:
        print(f'Skills operation finished, but automatic Codex policy update failed ({type(error).__name__}); run skillq auto-sync.',file=sys.stderr)
        if result == 0:
            return 70
    return result if result >= 0 else 128-result
