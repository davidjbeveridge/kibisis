"""age-encrypted, explicitly selected portable provider credentials.

No keychain/auth-file crawling, environment dump, native OAuth copying or plaintext
credential files. Values exist only in process memory and authenticated ciphertext.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from .core import RegistryError, canonical, validate


def _binary(name):
    binary=shutil.which(name)
    if not binary:raise RegistryError(name+' must be installed from its official package source')
    return binary


def _outside_git(path):
    path=Path(path).expanduser()
    if path.is_symlink():raise RegistryError('credential symlink destination refused')
    path=path.resolve()
    if any((p/'.git').exists() for p in path.parents):
        raise RegistryError('credential identities and snapshots must stay outside Git worktrees')
    return path


def _new_bytes(path,data):
    path=_outside_git(path)
    if not path.parent.is_dir():raise RegistryError('destination directory must already exist')
    with path.open('xb') as file:
        os.chmod(path,0o600);file.write(data);file.flush();os.fsync(file.fileno())
    return path


def identity_init(path):
    path=_outside_git(path)
    if path.exists():raise RegistryError('identity already exists; never replace a key')
    if not path.parent.is_dir():raise RegistryError('identity directory must already exist')
    # age-keygen creates the private file; only derive and return its public recipient.
    result=subprocess.run([_binary('age-keygen'),'-o',str(path)],capture_output=True,timeout=15)
    if result.returncode:raise RegistryError('identity creation failed; diagnostics suppressed')
    if path.stat().st_mode & 0o077:raise RegistryError('identity is not private')
    return {'identity':str(path),'recipient':identity_recipient(path),'privateValueIncluded':False}


def identity_recipient(path):
    path=Path(path).expanduser()
    if path.is_symlink() or not path.is_file() or path.stat().st_mode&0o077:
        raise RegistryError('private regular identity file required')
    result=subprocess.run([_binary('age-keygen'),'-y',str(path)],capture_output=True,text=True,timeout=15)
    recipient=result.stdout.strip()
    if result.returncode or not re.fullmatch(r'age1[a-z0-9]{58}',recipient):
        raise RegistryError('unsupported identity; output suppressed')
    return recipient


def bindings(doc, providers, scope):
    validate(doc,resolved=True)
    if not re.fullmatch(r'global|project:[A-Za-z0-9_.-]+',scope):raise RegistryError('explicit credential scope required')
    if not providers or len(set(providers))!=len(providers):raise RegistryError('select distinct explicit providers')
    identities={}
    for ident,entry in doc['capabilities'].items():
        if entry.get('kind')!='provider':continue
        identity=(entry.get('accountScope'),entry.get('upstreamIdentity') or ident)
        for ref in entry.get('secretRefs',{}).values():
            if ref in identities and identities[ref]!=identity:
                raise RegistryError('credential reference reused across distinct account/provider identities')
            identities[ref]=identity
    selected=[]
    for ident in sorted(providers):
        entry=doc['capabilities'].get(ident,{})
        if entry.get('kind')!='provider' or entry.get('portability')!='portable' or entry.get('auth')!='reference' or entry.get('omissions') or entry.get('accountScope')!=scope:
            raise RegistryError('only reviewed portable reference providers in the exact requested scope are exportable')
        refs=entry.get('secretRefs',{})
        if not refs or any(not re.fullmatch(r'env:[A-Z_][A-Z0-9_]*',ref) for ref in refs.values()):
            raise RegistryError('only explicit environment credential sources supported; no auth/session file import')
        for slot,ref in sorted(refs.items()):
            selected.append({'provider':ident,'scope':scope,'slot':slot,'reference':ref,
                             'endpoint':entry.get('endpoint'), 'upstreamIdentity':entry.get('upstreamIdentity'),
                             'adapter':entry.get('adapter')})
    # Distinct bindings may not alias one env name across account identities.
    if len({x['reference'] for x in selected})!=len(selected):raise RegistryError('credential references alias identities')
    return selected


def export_credentials(doc,providers,scope,recipients,out,environment=None):
    selected=bindings(doc,providers,scope);env=os.environ if environment is None else environment
    if not recipients or len(set(recipients))!=len(recipients) or any(not re.fullmatch(r'age1[a-z0-9]{58}',r) for r in recipients):
        raise RegistryError('explicit distinct native age recipients required')
    records=[]
    for binding in selected:
        name=binding['reference'][4:];value=env.get(name)
        if not isinstance(value,str) or not value or len(value)>100000 or '\x00' in value:
            raise RegistryError('selected credential source unavailable; no partial export or fallback')
        records.append({'binding':binding,'value':value})
    payload=canonical({'schemaVersion':1,'format':'capreg-provider-credentials','records':records}).encode()
    command=[_binary('age'),'--encrypt']
    for recipient in recipients:command+=['--recipient',recipient]
    result=subprocess.run(command,input=payload,capture_output=True,timeout=30)
    if result.returncode or not result.stdout.startswith(b'age-encryption.org/v1\n'):
        raise RegistryError('encryption failed; all output suppressed')
    target=_new_bytes(out,result.stdout)
    return {'encryptedFile':str(target),'credentials':len(records),'scope':scope,
            'recipients':len(recipients),'ciphertextSha256':hashlib.sha256(result.stdout).hexdigest(),
            'plaintextFilesWritten':False,'secretValuesIncluded':False}


def _decrypt(doc,providers,scope,archive,identity,return_ciphertext=False):
    selected=bindings(doc,providers,scope);identity_recipient(identity)
    archive=Path(archive).expanduser()
    if not archive.is_file() or archive.stat().st_size>8_000_000:raise RegistryError('bounded encrypted archive required')
    data=archive.read_bytes()
    if not data.startswith(b'age-encryption.org/v1\n'):raise RegistryError('age ciphertext required')
    result=subprocess.run([_binary('age'),'--decrypt','--identity',str(Path(identity).expanduser())],input=data,capture_output=True,timeout=30)
    if result.returncode or len(result.stdout)>4_000_000:raise RegistryError('decryption/authentication failed; no plaintext released')
    try:payload=json.loads(result.stdout)
    except ValueError:raise RegistryError('invalid encrypted payload; output suppressed') from None
    if not isinstance(payload,dict) or set(payload)!={'schemaVersion','format','records'} or payload['schemaVersion']!=1 or payload['format']!='capreg-provider-credentials' or not isinstance(payload['records'],list):
        raise RegistryError('unsupported encrypted payload')
    records=payload['records']
    if any(not isinstance(r,dict) or set(r)!={'binding','value'} or not isinstance(r['value'],str) or not r['value'] or len(r['value'])>100000 or '\x00' in r['value'] for r in records):
        raise RegistryError('invalid encrypted credential records')
    if [r['binding'] for r in records]!=selected:raise RegistryError('provider, account, endpoint or credential-reference binding changed; no rebind/fallback')
    values={r['binding']['reference'][4:]:r['value'] for r in records}
    return (values,data) if return_ciphertext else values


def check_credentials(doc,providers,scope,archive,identity):
    values=_decrypt(doc,providers,scope,archive,identity)
    return {'verified':True,'credentials':len(values),'scope':scope,'plaintextFilesWritten':False,'secretValuesIncluded':False}


def credential_exec(doc,providers,scope,archive,identity,argv):
    if not argv or not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file():
        raise RegistryError('explicit installed absolute executable required')
    values=_decrypt(doc,providers,scope,archive,identity);env=os.environ.copy()
    # Refuse replacement of a different already-provisioned identity/credential.
    if any(name in env and env[name]!=value for name,value in values.items()):
        raise RegistryError('existing credential differs; no environment overwrite')
    env.update(values)
    try:result=subprocess.run(argv,env=env,capture_output=True,timeout=120)
    except (OSError,subprocess.SubprocessError):raise RegistryError('credential-scoped command failed/timed out; all output suppressed') from None
    return {'executed':True,'exitCode':result.returncode,'scope':scope,'credentials':len(values),
            'childOutput':'suppressed','secretValuesIncluded':False,'plaintextFilesWritten':False}


def backup_ciphertext(source,out):
    source=Path(source).expanduser()
    if not source.is_file() or source.stat().st_size>8_000_000:raise RegistryError('bounded encrypted archive required')
    data=source.read_bytes()
    if not data.startswith(b'age-encryption.org/v1\n'):raise RegistryError('backup accepts age ciphertext only')
    target=_new_bytes(out,data)
    return {'backup':str(target),'ciphertextSha256':hashlib.sha256(data).hexdigest(),'plaintextFilesWritten':False}


def import_credentials(doc,providers,scope,archive,identity,out):
    # Verify and store the exact same ciphertext bytes, not a later reread.
    values,data=_decrypt(doc,providers,scope,archive,identity,return_ciphertext=True)
    target=_outside_git(out)
    if target.exists():
        if not target.is_file() or target.read_bytes()!=data:
            raise RegistryError('different encrypted snapshot already exists; choose new destination, never overwrite')
        changed=False
    else:_new_bytes(target,data);changed=True
    return {'verified':True,'importedFile':str(target),'changed':changed,'credentials':len(values),
            'scope':scope,'ciphertextSha256':hashlib.sha256(data).hexdigest(),
            'plaintextFilesWritten':False,'secretValuesIncluded':False}
