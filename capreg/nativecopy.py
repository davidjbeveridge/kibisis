"""Read-only native Codex inventory and local encrypted recovery copies.

No auth/session stores are opened, no Codex files written, no new client setup
activated, and raw config/runtime context is never made portable or peer-synced.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from .core import RegistryError,canonical,validate
from .credentials import identity_recipient,_outside_git,_binary
from .importers import checked_path,import_data,DENIED_PARTS


def _hash(data):return hashlib.sha256(data).hexdigest()


def copy_native(config,out,identity,home=None):
    home=Path(home or Path.home()).expanduser().resolve();config=checked_path(config).resolve()
    if config.name!='config.toml' or not config.is_relative_to(home):raise RegistryError('explicit local Codex config.toml required')
    recipient=identity_recipient(identity);out=_outside_git(out)
    if out.is_relative_to(config.parent) or out.is_relative_to(home/'.codex'):
        raise RegistryError('copy outputs stay outside all native Codex source directories')
    if out.exists():raise RegistryError('new nonexisting copy directory required; sources never replaced')
    raw=config.read_bytes()
    if len(raw)>2_000_000:raise RegistryError('config exceeds bounded copy scope')
    try:data=tomllib.loads(raw.decode())
    except (ValueError,UnicodeError):raise RegistryError('native config parse failed; source suppressed') from None
    sanitized=validate(import_data(data,'config.toml'))
    records=[{'kind':'native-config-local-recovery','source':str(config),'sha256':_hash(raw),'bytes':base64.b64encode(raw).decode()}]
    files={config:_hash(raw)};plugins=[];entrypoints=[];omitted=[]
    cache=home/'.codex/plugins/cache'
    versions=sorted(cache.glob('*/*/*')) if cache.is_dir() else []
    if len(versions)>500:raise RegistryError('plugin cache exceeds bounded copy scope')
    total=len(raw)
    for version in versions:
        # Only explicit manifest paths, never recursive cache/private-state crawl.
        for relative in ('.codex-plugin/plugin.json','.claude-plugin/plugin.json','plugin.json'):
            path=version/relative
            if not path.is_file():continue
            resolved=checked_path(path).resolve()
            if not resolved.is_relative_to(home):omitted.append({'kind':'plugin-manifest','reason':'external target'});continue
            if resolved in files:
                for item in plugins:
                    if item['source']==str(resolved):item.setdefault('cacheAliases',[]).append(str(path))
                continue
            content=resolved.read_bytes()
            if len(content)>256000:omitted.append({'kind':'plugin-manifest','reason':'size bound'});continue
            try:manifest=json.loads(content)
            except (ValueError,UnicodeError):omitted.append({'kind':'plugin-manifest','reason':'malformed'});continue
            if not isinstance(manifest,dict):continue
            item={'source':str(resolved),'sha256':_hash(content),'nativeHarness':'codex','copied':'encrypted manifest only','codeAndDependenciesCopied':False}
            for field in ('name','version'):
                value=manifest.get(field)
                if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.@/-]{1,120}',value):item[field]=value
            plugins.append(item);files[resolved]=_hash(content);total+=len(content)
            records.append({'kind':'native-plugin-manifest','source':str(resolved),'sha256':_hash(content),'bytes':base64.b64encode(content).decode()});break
    servers=data.get('mcp_servers',{})
    for name,entry in servers.items() if isinstance(servers,dict) else []:
        if not isinstance(entry,dict):continue
        candidates=[entry.get('command'),*(entry.get('args',[]) if isinstance(entry.get('args',[]),list) else [])]
        for value in candidates:
            if not isinstance(value,str) or not value.startswith('/') or Path(value).suffix not in ('.py','.js','.mjs','.sh'):continue
            try:path=checked_path(value).resolve()
            except (RegistryError,OSError):continue
            if not path.is_relative_to(home) or not path.is_file():continue
            if path in files:continue
            if path.stat().st_size>256000:omitted.append({'kind':'mcp-entrypoint','reason':'size bound'});continue
            content=path.read_bytes();total+=len(content);files[path]=_hash(content)
            records.append({'kind':'native-mcp-entrypoint-local-recovery','source':str(path),'sha256':_hash(content),'bytes':base64.b64encode(content).decode()})
            entrypoints.append({'source':str(path),'sha256':_hash(content),'dependenciesCopied':False,'activation':False})
    if total>20_000_000:raise RegistryError('native local recovery copy exceeds total bound')
    payload=canonical({'schemaVersion':1,'format':'capreg-native-local-recovery','records':records}).encode()
    result=subprocess.run([_binary('age'),'--encrypt','--recipient',recipient],input=payload,capture_output=True,timeout=30)
    if result.returncode:raise RegistryError('native recovery encryption failed; output suppressed')
    # Refuse inconsistent reads rather than locking or changing native clients.
    if any(not path.is_file() or _hash(path.read_bytes())!=sha for path,sha in files.items()):
        raise RegistryError('native source changed during read-only copy; retry with new destination')
    out.mkdir(mode=0o700)
    encrypted=out/'native-local-recovery.age'
    with encrypted.open('xb') as stream:os.chmod(encrypted,0o600);stream.write(result.stdout)
    report={'schemaVersion':1,'configSha256':_hash(raw),'sourceConfig':str(config),'sourceFilesUnchanged':True,
            'configMcpEntries':len(servers),'configPluginEntries':len(data.get('plugins',{})),
            'copiedPluginManifests':plugins,'copiedMcpEntrypoints':entrypoints,'encryptedFiles':len(records),
            'authStoresRead':False,'nativeAuthSessionTokensMigrated':False,'codexFilesChanged':False,'activated':False,
            'rawRecoveryScope':'local only; native/runtime context is not portable and must not be peer synced',
            'omissions':omitted,'pluginBinariesAndDependenciesMigrated':False}
    for name,value in [('registry-copy.json',sanitized),('copy-report.json',report)]:
        with (out/name).open('x') as stream:os.chmod(out/name,0o600);stream.write(canonical(value))
    return {'copyDirectory':str(out),'encryptedFiles':len(records),'mcpEntries':len(servers),'pluginEntries':len(data.get('plugins',{})),
            'sourceFilesUnchanged':True,'codexFilesChanged':False,'authStoresRead':False,'activated':False}


def verify_native_copy(copy,identity):
    root=Path(copy).expanduser();report=json.loads((root/'copy-report.json').read_text());identity_recipient(identity)
    archive=root/'native-local-recovery.age'
    if not archive.is_file() or archive.stat().st_size>32_000_000:raise RegistryError('bounded native recovery archive required')
    result=subprocess.run([_binary('age'),'--decrypt','--identity',str(Path(identity).expanduser())],input=archive.read_bytes(),capture_output=True,timeout=30)
    if result.returncode or len(result.stdout)>32_000_000:raise RegistryError('native recovery authentication failed; output suppressed')
    try:payload=json.loads(result.stdout)
    except ValueError:raise RegistryError('invalid native recovery payload; output suppressed') from None
    if set(payload)!={'schemaVersion','format','records'} or payload.get('format')!='capreg-native-local-recovery' or payload.get('schemaVersion')!=1 or not isinstance(payload['records'],list) or len(payload['records'])>1000:
        raise RegistryError('invalid native recovery payload')
    files={};kinds={}
    for record in payload['records']:
        if not isinstance(record,dict) or set(record)!={'kind','source','sha256','bytes'} or record['kind'] not in ('native-config-local-recovery','native-plugin-manifest','native-mcp-entrypoint-local-recovery'):
            raise RegistryError('invalid native recovery record')
        content=base64.b64decode(record['bytes'],validate=True)
        if _hash(content)!=record['sha256'] or record['source'] in files:raise RegistryError('native copied bytes mismatch')
        files[record['source']]=content;kinds.setdefault(record['kind'],[]).append(record)
    configs=kinds.get('native-config-local-recovery',[])
    if len(configs)!=1 or configs[0]['source']!=report['sourceConfig'] or configs[0]['sha256']!=report['configSha256'] or len(files)!=report['encryptedFiles']:
        raise RegistryError('native report/config binding mismatch')
    data=tomllib.loads(files[configs[0]['source']].decode())
    expected=validate(import_data(data,'config.toml'))
    actual=validate(json.loads((root/'registry-copy.json').read_text()))
    if canonical(actual)!=canonical(expected):raise RegistryError('sanitized registry does not match authenticated original config')
    if report['configMcpEntries']!=len(data.get('mcp_servers',{})) or report['configPluginEntries']!=len(data.get('plugins',{})):
        raise RegistryError('native source count mismatch')
    for kind,field in [('native-plugin-manifest','copiedPluginManifests'),('native-mcp-entrypoint-local-recovery','copiedMcpEntrypoints')]:
        recorded={(item['source'],item['sha256']) for item in kinds.get(kind,[])}
        described={(item['source'],item['sha256']) for item in report[field]}
        if recorded!=described or len(recorded)!=len(report[field]):raise RegistryError('native report file binding mismatch')
    for item in report['copiedPluginManifests']:
        manifest=json.loads(files[item['source']])
        for field in ('name','version'):
            value=manifest.get(field)
            expected=value if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.@/-]{1,120}',value) else None
            if item.get(field)!=expected:raise RegistryError('plugin manifest identity mismatch')
        if item.get('nativeHarness')!='codex' or item.get('codeAndDependenciesCopied') is not False:
            raise RegistryError('plugin copy ownership mismatch')
    if any(item.get('dependenciesCopied') is not False or item.get('activation') is not False for item in report['copiedMcpEntrypoints']):
        raise RegistryError('native entrypoint copy activation mismatch')
    if any(report.get(field) is not False for field in ('authStoresRead','nativeAuthSessionTokensMigrated','codexFilesChanged','activated','pluginBinariesAndDependenciesMigrated')):
        raise RegistryError('native copy claims incompatible activation or credential migration')
    return {'verified':True,'encryptedFiles':len(files),'plaintextFilesWritten':False,
            'codexFilesChanged':False,'activated':False,'nativeAuthSessionTokensMigrated':False}


def native_readiness(config):
    """Local native connection inventory, not a login/remote-health assertion.

    Never execute launchers, read auth stores, return inline values, or infer that
    copying a server's metadata makes its installation/session portable.
    """
    config=checked_path(config);raw=config.read_bytes()
    if len(raw)>2_000_000:raise RegistryError('bounded native configuration required')
    data=tomllib.loads(raw.decode());servers=data.get('mcp_servers',{})
    if not isinstance(servers,dict):raise RegistryError('MCP definitions must be an object')
    results=[]
    for name,entry in sorted(servers.items()):
        if not isinstance(entry,dict):continue
        safe_name=name if isinstance(name,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}',name) else 'unrecognized-name'
        row={'server':safe_name,'enabled':entry.get('enabled',True) is True,
             'owningHarness':'codex','nativeConfigurationPreserved':True,
             'authStatus':'not tested; retain authentication in owning native client',
             'portableCredentialsMigrated':False,'remoteHealthChecked':False,
             'inlineEnvironmentEntriesOmitted':len(entry.get('env',{})) if isinstance(entry.get('env'),dict) else 0,
             'inlineHeadersOmitted':bool(entry.get('http_headers') or entry.get('headers'))}
        refs=entry.get('env_vars',[]) if isinstance(entry.get('env_vars'),list) else []
        if isinstance(entry.get('bearer_token_env_var'),str):refs=[*refs,entry['bearer_token_env_var']]
        refs=[ref for ref in refs if isinstance(ref,str) and re.fullmatch(r'[A-Z_][A-Z0-9_]{0,100}',ref)]
        row['declaredEnvironmentReferences']=len(refs)
        row['referencesPresentInInspectorEnvironment']=sum(bool(os.environ.get(ref)) for ref in refs)
        if 'command'in entry:
            command=entry['command'];row['transport']='stdio';available=False
            if isinstance(command,str) and re.fullmatch(r'[~/A-Za-z0-9_.+-]+',command):
                path=Path(command).expanduser()
                available=path.is_file() and os.access(path,os.X_OK) if path.is_absolute() else shutil.which(command) is not None
            row['launcherAvailable']=available
            paths=[Path(arg).expanduser() for arg in entry.get('args',[]) if isinstance(arg,str) and arg.startswith('/') and Path(arg).suffix in ('.py','.js','.mjs','.sh')]
            row['explicitLocalEntrypoints']=len(paths);row['missingExplicitLocalEntrypoints']=sum(not p.is_file() for p in paths)
            row['readiness']='launcher missing' if not available else ('local entrypoint missing' if row['missingExplicitLocalEntrypoints'] else 'launcher present; dependencies, permissions and service authentication unverified')
        elif 'url'in entry:
            row['transport']='http';row['readiness']='retain native endpoint/authentication; not ported or contacted'
        else:row['transport']='unknown';row['readiness']='needs native definition review'
        if not row['enabled']:row['readiness']='disabled natively; remains disabled'
        results.append(row)
    return {'schemaVersion':1,'configSha256':_hash(raw),'servers':results,'serverCount':len(results),
            'authStoresRead':False,'executablesRun':False,'networkRequests':False,'nativeConfigurationChanged':False,
            'secretValuesIncluded':False,'sourceUnchanged':config.read_bytes()==raw}
