"""Automatic metadata-only exchange over existing strict SSH access.

No credentials, machine overlays, Codex files, listeners, SSH enrollment or forced
merges. Each peer validates and merges its own repository under the same lock as
manual peer operations. Either independent history can recover the other peer.
"""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import uuid
from .core import RegistryError,canonical
from .peers import _repo,_clean,_git,peer_lock,export_peer,import_peer,preview_peer,merge_peer


def _now():return datetime.now(timezone.utc).isoformat()


def _exchange(path,repo):
    original=Path(path).expanduser()
    if original.is_symlink():raise RegistryError('sync directory symlink refused')
    path=original.resolve()
    if '.codex' in path.parts:raise RegistryError('sync state must not be written under Codex setup')
    if path==repo or path.is_relative_to(repo):raise RegistryError('sync exchange stays outside versioned repository')
    path.mkdir(parents=True,exist_ok=True)
    return path


def _json_replace(path,value):
    if path.is_symlink():raise RegistryError('sync state symlink refused')
    fd,temp=tempfile.mkstemp(prefix='.sync-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:stream.write(canonical(value));stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)


def _publish(repo,exchange):
    head=_git(repo,'rev-parse','HEAD').stdout.strip()
    temporary=exchange/('publish-'+uuid.uuid4().hex+'.bundle')
    export_peer(repo,temporary)
    final=exchange/'outgoing.bundle'
    if final.is_symlink():raise RegistryError('outbox symlink refused')
    os.replace(temporary,final)
    return head


def local_exchange(repo,exchange,peer,incoming=None):
    repo=_repo(repo);exchange=_exchange(exchange,repo)
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}',peer):raise RegistryError('invalid peer identity')
    own_peer=json.loads((repo/'.git/capreg-peer.json').read_text())['peer']
    if own_peer==peer or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}',own_peer):
        raise RegistryError('distinct reviewed peer identities required')
    with peer_lock(repo):
        if _git(repo,'status','--porcelain').stdout:
            return {'status':'local-dirty','peer':own_peer,'workingFilesChanged':False,'credentialsIncluded':False}
        result={'status':'published','peer':own_peer,'workingFilesChanged':False,'credentialsIncluded':False}
        if incoming:
            path=Path(incoming).expanduser().resolve()
            if path.parent!=exchange or not re.fullmatch(r'from-[A-Za-z0-9_-]+-[a-f0-9]{32}\.bundle',path.name):
                raise RegistryError('incoming file must be a unique sync staging bundle')
            import_peer(repo,path,peer)
            plan=preview_peer(repo,peer)
            if plan['mergeable']:
                before=plan['head'];merged=merge_peer(repo,peer,before,plan['incoming'])
                result.update(status='merged',workingFilesChanged=merged['commit']!=before)
            else:result.update(status='conflict',conflicts=plan['conflicts'])
            # Its verified history is now retained in the peer repository.
            path.unlink()
        result['head']=_publish(repo,exchange)
        return result


def _transport(argv):
    process=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    try:stdout,_=process.communicate(timeout=45)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGTERM)
        try:process.communicate(timeout=2)
        except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.communicate()
        raise RegistryError('peer transport timed out; no trust or security setting changed') from None
    if process.returncode:raise RegistryError('peer transport unavailable; existing SSH trust/authentication unchanged')
    if len(stdout)>1_000_000:raise RegistryError('peer transport response exceeded bound')
    return stdout


def settings_load(path):
    data=json.loads(Path(path).expanduser().read_text())
    required={'schemaVersion','repo','exchange','remoteHost','remoteRepo','remoteExchange','remoteRoot','remotePython','remotePeer'}
    if not isinstance(data,dict) or set(data)!=required or data['schemaVersion']!=1:raise RegistryError('invalid local sync settings')
    if not isinstance(data['remoteHost'],str) or not isinstance(data['remotePeer'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9.-]{0,79}',data['remoteHost']) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}',data['remotePeer']):
        raise RegistryError('reviewed SSH alias and peer name required')
    for key in ('repo','exchange','remoteRepo','remoteExchange','remoteRoot','remotePython'):
        if not isinstance(data[key],str) or not re.fullmatch(r'/[A-Za-z0-9_./@+-]+',data[key]) or '..' in Path(data[key]).parts:
            raise RegistryError('explicit safe absolute sync paths required')
    if any('.codex' in Path(data[key]).parts for key in ('repo','exchange','remoteRepo','remoteExchange')):
        raise RegistryError('automatic sync repositories/state stay outside native Codex setup')
    if data['repo']==data['remoteRepo'] and data['remoteHost'] in ('localhost','127.0.0.1'):
        raise RegistryError('self-sync refused')
    return data


def _remote(settings,local_peer,incoming=None):
    args=[settings['remotePython'],'-m','capreg','sync-local','--repo',settings['remoteRepo'],
          '--exchange',settings['remoteExchange'],'--peer',local_peer]
    if incoming:args+=['--incoming',incoming]
    command='cd '+shlex.quote(settings['remoteRoot'])+' && '+' '.join(shlex.quote(arg) for arg in args)
    result=_transport([shutil.which('ssh') or 'ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UpdateHostKeys=no','-o','ConnectTimeout=8',settings['remoteHost'],command])
    data=json.loads(result)
    if not isinstance(data,dict) or data.get('peer')!=settings['remotePeer'] or data.get('status') not in ('local-dirty','published','merged','conflict'):
        raise RegistryError('invalid peer response')
    return data


def _copy(source,target):
    _transport([shutil.which('scp') or 'scp','-q','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UpdateHostKeys=no','-o','ConnectTimeout=8',source,target])


def sync_once(settings_path):
    settings_path=Path(settings_path).expanduser().resolve()
    state_path=None;fallback=settings_path.parent/'sync-error.json'
    state={'schemaVersion':1,'attemptedAt':_now(),'credentialsIncluded':False,'codexFilesChanged':False}
    # Do not hold a local repository lock during network I/O: symmetric workers
    # could otherwise wait on one another. Every local mutation is locked.
    try:
        settings=settings_load(settings_path)
        exchange=_exchange(settings['exchange'],Path(settings['repo']).resolve())
        state_path=exchange/'status.json'
        if state_path.is_symlink():raise RegistryError('sync state symlink refused')
        if state_path.is_file():
            try:
                previous=json.loads(state_path.read_text())
                if not isinstance(previous,dict):previous={}
                if previous.get('lastConvergedAt'):state['lastConvergedAt']=previous['lastConvergedAt']
            except ValueError:pass
        repo=_repo(settings['repo'])
        local_peer=json.loads((repo/'.git/capreg-peer.json').read_text())['peer']
        local=local_exchange(repo,exchange,settings['remotePeer'])
        if local['status']=='local-dirty':state.update(status='local-dirty')
        else:
            remote=_remote(settings,local_peer)
            if remote['status']=='local-dirty':state.update(status='remote-dirty',localHead=local['head'])
            else:
                incoming=exchange/('from-'+settings['remotePeer']+'-'+uuid.uuid4().hex+'.bundle')
                _copy(settings['remoteHost']+':'+settings['remoteExchange']+'/outgoing.bundle',str(incoming))
                local=local_exchange(repo,exchange,settings['remotePeer'],incoming)
                if local['status'] in ('conflict','local-dirty'):
                    state.update(local,status=local['status'])
                else:
                    remote_incoming=settings['remoteExchange']+'/from-'+local_peer+'-'+uuid.uuid4().hex+'.bundle'
                    _copy(str(exchange/'outgoing.bundle'),settings['remoteHost']+':'+remote_incoming)
                    remote=_remote(settings,local_peer,remote_incoming)
                    state.update(status='converged' if remote.get('head')==local['head'] else remote['status'] if remote['status'] in ('conflict','local-dirty') else 'pending',localHead=local['head'],remoteHead=remote.get('head'))
                    if state['status']=='converged':state['lastConvergedAt']=_now()
    except (RegistryError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        state.update(status='blocked-or-offline',diagnostic='Peer unavailable, busy, or invalid; no forced merge or SSH trust change. Local work retained.')
    try:
        target=state_path or fallback
        if '.codex' in target.parts:raise RegistryError('no Codex state writes')
        _json_replace(target,state)
    except (OSError,RegistryError):
        state['statusReportingFailed']=True
        try:
            if '.codex' in fallback.parts:raise RegistryError('no Codex state writes')
            _json_replace(fallback,state)
        except (OSError,RegistryError):
            import sys
            print('capreg: sync status cannot be written; inspect local settings/state permissions.',file=sys.stderr)
    return state


def service_manifest(settings_path,root,python,interval=60):
    settings=settings_load(settings_path)
    if '.codex' in Path(settings_path).expanduser().resolve().parts:
        raise RegistryError('scheduler settings/logs stay outside native Codex setup')
    if interval<30 or interval>3600:raise RegistryError('sync interval must be 30..3600 seconds')
    executable=Path(python).expanduser()
    if not executable.is_absolute() or not executable.is_file():raise RegistryError('existing absolute scheduler interpreter required')
    return {'Label':'com.capreg.peer-sync','ProgramArguments':[str(executable),'-m','capreg','sync-once','--settings',str(Path(settings_path).expanduser().resolve())],
            'WorkingDirectory':str(Path(root).expanduser().resolve()),'RunAtLoad':True,'StartInterval':interval,
            'StandardOutPath':'/dev/null','StandardErrorPath':str(Path(settings_path).expanduser().resolve().parent/'sync-service-error.log'),'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'}}
