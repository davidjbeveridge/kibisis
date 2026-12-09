#!/usr/bin/env python3
"""Install/remove installer wrappers, Codex hooks, and a native event watcher."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import skillq as q

HOME=Path.home()
LIBRARY=HOME/'.local/share/skill-directory'
STATE=HOME/'.local/state/skill-directory'
MANIFEST=STATE/'installation.json'
LABEL='local.skillq.automatic'
PLIST=HOME/'Library/LaunchAgents'/f'{LABEL}.plist'
AUTOMATIC_INSTRUCTION='Global and project skill installs synchronize automatically through the npx wrapper and filesystem watcher. Run `~/.local/bin/skillq sync-codex` after plugin changes; use `skillq auto-sync` for immediate local repair.'


def rewrite_instructions(manifest,enabled):
    replacements=[
        (HOME/'.codex/AGENTS.md','After installing/updating global skills or plugins, run `~/.local/bin/skillq sync-codex`.'),
        (HOME/'.agents/skills/skill-search/SKILL.md',"After adding/updating global skills or plugins, run `~/.local/bin/skillq sync-codex` to keep Codex's initial catalog small."),
    ]
    tracked={change['path']:change for change in manifest['changes']}
    for path,manual in replacements:
        old,new=(manual,AUTOMATIC_INSTRUCTION) if enabled else (AUTOMATIC_INSTRUCTION,manual)
        if path.is_file() and old in (text:=path.read_text()):
            change=tracked.get(str(path));current=signature(path)
            atomic_bytes(path,text.replace(old,new).encode(),path.stat().st_mode&0o777)
            if change and change.get('after')==current:change['after']=signature(path)


def signature(path):
    if path.is_symlink():return 'link:'+str(path.readlink())
    return 'sha256:'+hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def service_loaded():
    return subprocess.run(['/bin/launchctl','print',f'gui/{os.getuid()}/{LABEL}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0


def stop_service():
    if service_loaded():
        subprocess.run(['/bin/launchctl','bootout',f'gui/{os.getuid()}/{LABEL}'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def atomic_bytes(path,data,mode):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,temp=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as out:out.write(data)
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)


def remove():
    with q.state_lock():
        manifest=json.loads(MANIFEST.read_text())
        changes=[c for c in manifest['changes'] if c.get('component')=='automatic']
        conflicts=[c['path'] for c in changes if signature(Path(c['path']))!=c['after']]
        if conflicts:raise ValueError('Automatic integration changed since installation; reconcile it before removal: '+', '.join(conflicts))
        stop_service()
        for change in reversed(changes):
            path=Path(change['path'])
            if path.exists() or path.is_symlink():path.unlink()
            if change['before'] is None:continue
            if change['before'].startswith('link:'):path.symlink_to(change['before'][5:])
            else:atomic_bytes(path,(STATE/change['backup']).read_bytes(),change['mode'])
        rewrite_instructions(manifest,False)
        manifest['changes']=[c for c in manifest['changes'] if c.get('component')!='automatic']
        manifest.pop('automatic',None)
        q.atomic_text(MANIFEST,json.dumps(manifest,indent=2)+'\n',0o600)
    print('Removed automatic integration; existing skill policies and recovery snapshots remain.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remove',action='store_true')
    parser.add_argument('--with-hooks',action='store_true',help='Register optional Codex hooks, which require human review/trust in /hooks')
    args=parser.parse_args()
    if args.remove:return remove()
    if not MANIFEST.is_file():raise ValueError('Install the base skill-directory package first.')
    here=Path(__file__).resolve().parent
    previous_plist=plistlib.loads(PLIST.read_bytes()) if PLIST.is_file() else None
    was_loaded=service_loaded()
    python=sys.executable
    if not python:raise ValueError('Python 3.11+ is required')
    # Use the stable Homebrew link when it resolves to the current interpreter.
    for stable in [Path(f'/opt/homebrew/bin/python{sys.version_info.major}.{sys.version_info.minor}'),Path('/opt/homebrew/bin/python3')]:
        if stable.is_file() and stable.resolve()==Path(sys.executable).resolve():
            python=str(stable)
            break
    target=HOME/'.local/bin/npx'
    config_file=HOME/'.config/skill-directory/automatic.json'
    if config_file.is_file():real_npx=json.loads(config_file.read_text())['real_npx']
    else:real_npx=shutil.which('npx')
    if not real_npx or Path(real_npx).resolve()==(LIBRARY/'npx_wrapper.py').resolve():raise ValueError('Original npx executable is unavailable')
    if (target.exists() or target.is_symlink()) and not (target.is_symlink() and target.resolve()==(LIBRARY/'npx_wrapper.py').resolve()):
        raise ValueError('An unrelated ~/.local/bin/npx exists; refusing to replace it.')
    STATE.mkdir(parents=True,exist_ok=True,mode=0o700);STATE.chmod(0o700)
    logs=STATE/'logs';logs.mkdir(mode=0o700,exist_ok=True)
    for name in ['watcher.stdout','watcher.stderr']:
        path=logs/name
        path.touch(mode=0o600,exist_ok=True);path.chmod(0o600)
    with tempfile.TemporaryDirectory(prefix='skillq-build-') as temporary:
        binary=Path(temporary)/'skill-events'
        subprocess.run(['/usr/bin/swiftc','-O',str(here/'SkillEvents.swift'),'-o',str(binary)],check=True,stdout=subprocess.DEVNULL)
        compiled=binary.read_bytes()
    with q.state_lock():
        manifest=json.loads(MANIFEST.read_text())
        by_path={c['path']:c for c in manifest['changes']}
        def remember(path,component=None):
            key=str(path);current=signature(path)
            if key not in by_path:
                change={'path':key,'before':current}
                if current and not current.startswith('link:'):
                    backup='automatic-'+hashlib.sha256(key.encode()).hexdigest()+'.original'
                    atomic_bytes(STATE/backup,path.read_bytes(),0o600)
                    change.update(backup=backup,mode=path.stat().st_mode&0o777)
                if component:change['component']=component
                manifest['changes'].append(change);by_path[key]=change
            elif component and by_path[key].get('component')!=component:
                raise ValueError('Asset belongs to another installation component: '+key)
            return by_path[key]
        def write(path,data,mode=0o644,component=None):
            change=remember(path,component)
            atomic_bytes(path,data,mode)
            change['after']=signature(path)
        # Code remains usable after removing automatic triggers.
        for name in ['skillq.py','automatic.py','registration.py','shared_library.py','harnesses.py','npx_wrapper.py','install.py','install_automatic.py','SkillEvents.swift','test_automatic.py','test_registration.py','test_plugin_events.py','test_skillq.py','test_install.py','test_shared_library.py','README.md','INSTRUCTIONS.md']:
            write(LIBRARY/name,(here/name).read_bytes(),0o755 if name.endswith('.py') else 0o644)
        from harnesses import configure_instructions, configure_launchers
        configure_instructions(write)
        launchers = configure_launchers(write)
        config = q.settings()
        if not config.get('shared_library'):
            config['shared_library'] = True
            write(q.CONFIG, (json.dumps(config, indent=2)+'\n').encode(), 0o600)
        rewrite_instructions(manifest,True)
        write(LIBRARY/'skill-events',compiled,0o755,'automatic')
        write(config_file,(json.dumps({'real_npx':real_npx,'python':python,'label':LABEL},indent=2)+'\n').encode(),0o600,'automatic')
        change=remember(target,'automatic')
        if target.is_symlink():target.unlink()
        target.parent.mkdir(parents=True,exist_ok=True)
        target.symlink_to(LIBRARY/'npx_wrapper.py');change['after']=signature(target)
        hook_command=f'{python} {LIBRARY}/skillq.py auto-sync --hook'
        if args.with_hooks:
            hooks_file=HOME/'.codex/hooks.json'
            hooks=json.loads(hooks_file.read_text()) if hooks_file.is_file() else {'hooks':{}}
            # Preserve existing hooks. Never manufacture Codex trust receipts.
            for event in ['SessionStart','UserPromptSubmit','PostToolUse']:
                entries=hooks.setdefault('hooks',{}).setdefault(event,[])
                found=any(h.get('command')==hook_command for entry in entries for h in entry.get('hooks',[]))
                if not found:
                    entry={'hooks':[{'type':'command','command':hook_command,'timeout':10,'statusMessage':'Applying selective skill policies'}]}
                    if event=='PostToolUse':entry['matcher']='.*'
                    entries.append(entry)
            mode=hooks_file.stat().st_mode&0o777 if hooks_file.exists() else 0o644
            write(hooks_file,(json.dumps(hooks,indent=2)+'\n').encode(),mode,'automatic')
        plist={'Label':LABEL,'ProgramArguments':[str(LIBRARY/'skill-events'),str(HOME),python,str(LIBRARY/'skillq.py')],
               'RunAtLoad':True,'KeepAlive':True,'ProcessType':'Background',
               'EnvironmentVariables':{'HOME':str(HOME),'PATH':f'{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'},
               'StandardOutPath':str(logs/'watcher.stdout'),'StandardErrorPath':str(logs/'watcher.stderr')}
        write(PLIST,plistlib.dumps(plist),0o644,'automatic')
        manifest['automatic']={'label':LABEL,'hooks_registered':args.with_hooks,'plist':str(PLIST)}
        q.atomic_text(MANIFEST,json.dumps(manifest,indent=2)+'\n',0o600)
    # Check foreground processing before registering the durable service.
    subprocess.run([python,str(LIBRARY/'skillq.py'),'auto-sync','--source','watcher','--cwd',str(HOME)],check=True)
    if was_loaded and previous_plist==plist and service_loaded():
        # Updating executable contents does not require unregistering a stable
        # job. kickstart avoids launchd's asynchronous bootout/bootstrap race.
        subprocess.run(['/bin/launchctl','kickstart','-k',f'gui/{os.getuid()}/{LABEL}'],check=True)
    else:
        stop_service()
        subprocess.run(['/bin/launchctl','bootstrap',f'gui/{os.getuid()}',str(PLIST)],check=True)
    print(json.dumps({'installed':True,'service':LABEL,'npx_wrapper':str(target),'hooks_registered':args.with_hooks,'direct_launchers':launchers},indent=2))


if __name__=='__main__':
    try:main()
    except (OSError,ValueError,subprocess.CalledProcessError) as error:
        print(f'automatic integration failed ({type(error).__name__}): {error}',file=sys.stderr)
        sys.exit(1)
