"""Reviewed multi-lane generation. Local specs are never synchronized installers.

There is no live activation, credential export, package resolver or arbitrary
command runner here. Only explicitly selected installed binaries are probed.
"""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .core import RegistryError,canonical,load,resolve
from .managed import local_path,machine_state,prepare,report,runtime_pins,runtime_env_config
from .operations import atomic_json,digest


def diagnostic(error):
    # Only exact trusted constant messages may become operator diagnostics.
    known={
      'initialize this machine before approval':('needs-machine-init','Initialize a local ledger with machine-init; review installations and approvals separately.'),
      'pinned local client missing; review and stage an installer locally, never from sync':('needs-reviewed-local-install','Stage the pinned official runtime locally and review provenance; no synced install command is accepted.'),
      'approved installed SDK/source prerequisites missing; install/review locally first':('needs-reviewed-local-sdk','Select the reviewed installed MCP SDK; do not install dependencies from synchronized metadata.'),
      'operator lanes require matching approvedInstalled profiles':('needs-approved-installed-profile','Use an explicit profile for this harness with approvedInstalled true; this grants no entry approvals.'),
      'operator inputs, approval/auth readiness, version or preview changed; regenerate plan':('stale-plan','Preserve changes and generate a new plan for review.'),
      'candidate or registry changed; regenerate writeback preview':('stale-writeback-plan','Preserve both versions and review a new metadata diff.'),
      'existing reviewed ownership differs; no override':('ownership-conflict','Keep the current owner; resolve ownership explicitly before another preview.'),
      'unrecorded partial lane preserved; inspect it and select a new destination':('partial-lane-preserved','Keep the partial directory as evidence and generate into a new destination.'),
      'operator generation busy; retry after the other operation completes':('busy','Wait for the cooperating operation; do not remove its lock.'),
    }
    code,step=known.get(str(error),('invalid-or-blocked-operator-operation','Check the local spec, current hashes and new output paths; raw diagnostics are suppressed.'))
    return {'state':'blocked','blocker':code,'nextAction':step,'activeProfilesChanged':False}


def read_local(path):
    path=local_path(path)
    try:return json.loads(path.read_text())
    except (OSError,ValueError):raise RegistryError('invalid local operator document') from None


def create(path,value):
    path=local_path(path)
    if not path.parent.is_dir():raise RegistryError('create the private operator directory first')
    with open(path,'x',opener=lambda p,f:os.open(p,f,0o600)) as stream:stream.write(canonical(value))
    return {'path':str(path),'sha256':digest(path)}


def spec_from_setups(setups,out,owner,catalog_state=None,catalog_binding=None,catalog_session_file=None,proposal_queue=None):
    if not owner.strip() or len(owner)>100:raise RegistryError('explicit reviewed owner required')
    lanes=[];common=None
    for value in setups:
        name,separator,directory=value.partition('=')
        if not separator:raise RegistryError('use lane-name=/absolute/generated/setup')
        m=read_local(local_path(directory)/'manifest.json')
        base={k:m[k] for k in ('configs','ledger','sdk')}
        if common is not None and common!=base:raise RegistryError('lane setups must share the same registry inputs, ledger and SDK')
        common=base
        if digest(m['executable'])!=m['executableSha256']:raise RegistryError('installed executable differs from the reviewed setup pin')
        lanes.append({'name':name,'client':m['client'],'profile':m['profile'],'executable':m['executable'],
                      'opencodeMajor':m.get('opencodeMajor',1),'toolOnly':m.get('toolOnly',False)})
    if not lanes:raise RegistryError('select at least one existing isolated setup')
    spec={'schemaVersion':1,'owner':owner,**common,'lanes':lanes}
    if catalog_binding or catalog_session_file:
        if not catalog_state:raise RegistryError('select a local catalog state before binding account discovery')
    if catalog_state:
        discovery={'state':str(local_path(catalog_state))}
        if catalog_binding:discovery['binding']=str(local_path(catalog_binding))
        if catalog_session_file:discovery['sessionFile']=str(local_path(catalog_session_file))
        documents=[load(p) for p in common['configs']];profiles=deepcopy(resolve(documents).get('profiles',{}))
        for lane in lanes:profiles[lane['profile']]['catalogAdapters']=['composio']
        profile_path=local_path(out).with_name(local_path(out).stem+'.profiles.json')
        profile_doc=deepcopy(next((d for d in documents if d['layer']=='profile'),{'schemaVersion':1,'layer':'profile','capabilities':{}}))
        profile_doc['profiles']=profiles
        create(profile_path,profile_doc)
        spec['configs']=[p for p,d in zip(common['configs'],documents) if d['layer']!='profile']+[str(profile_path)]
        spec['discovery']=discovery
    if proposal_queue:spec['proposalQueue']=str(local_path(proposal_queue))
    validate_spec(spec)
    return create(out,spec)


def validate_spec(s):
    required={'schemaVersion','owner','configs','ledger','sdk','lanes'}
    if (not isinstance(s,dict) or not required<=set(s) or set(s)-required-{'discovery','proposalQueue'} or s['schemaVersion']!=1
            or not isinstance(s['owner'],str) or not s['owner'].strip() or len(s['owner'])>100
            or not isinstance(s['configs'],list) or not 1<=len(s['configs'])<=4
            or any(not isinstance(p,str) or not Path(p).is_absolute() for p in s['configs'])
            or not isinstance(s['sdk'],str) or not Path(s['sdk']).is_absolute()
            or not isinstance(s['lanes'],list) or not 1<=len(s['lanes'])<=8):
        raise RegistryError('invalid operator spec')
    local_path(s['ledger']);names=set()
    if 'proposalQueue' in s:local_path(s['proposalQueue'])
    if 'discovery' in s:
        discovery=s['discovery']
        if not isinstance(discovery,dict) or 'state' not in discovery or set(discovery)-{'state','binding','sessionFile'}:
            raise RegistryError('invalid local discovery references')
        for value in discovery.values():local_path(value)
    for lane in s['lanes']:
        if (set(lane)!={'name','client','profile','executable','opencodeMajor','toolOnly'}
                or not isinstance(lane['name'],str) or not re.fullmatch('[a-z][a-z0-9-]{0,39}',lane['name'])
                or lane['name'] in names or lane['client'] not in ('paperclip','opencode','codex')
                or type(lane['opencodeMajor']) is not int or lane['opencodeMajor'] not in (1,2)
                or type(lane['toolOnly']) is not bool or not isinstance(lane['profile'],str)
                or not isinstance(lane['executable'],str) or not Path(lane['executable']).is_absolute()
                or lane['client']=='codex' and lane['opencodeMajor']!=1):
            raise RegistryError('invalid or duplicate operator lane')
        names.add(lane['name'])
    return s


def discovery_env(spec,target):
    result={'CAPREG_CLIENT_SETUP':str(target)}
    if spec.get('proposalQueue'):result['CAPREG_PROPOSAL_DIR']=spec['proposalQueue']
    names={'state':'CAPREG_COMPOSIO_STATE','binding':'CAPREG_COMPOSIO_BINDING','sessionFile':'CAPREG_COMPOSIO_SESSION_FILE'}
    result.update({names[k]:str(v) for k,v in spec.get('discovery',{}).items()})
    return result


@contextmanager
def lane_env(ledger,version):
    old={k:os.environ.get(k) for k in ('CAPREG_MACHINE_STATE','CAPREG_CLIENT_VERSION')}
    os.environ.update({'CAPREG_MACHINE_STATE':str(ledger),'CAPREG_CLIENT_VERSION':version})
    try:yield
    finally:
        for k,v in old.items():
            if v is None:os.environ.pop(k,None)
            else:os.environ[k]=v


def version_of(executable):
    from .runtime import _minimal_env
    with tempfile.TemporaryDirectory(prefix='capreg-version-') as scratch:
        env=_minimal_env();env.update({k:scratch for k in ('HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME','XDG_STATE_HOME')})
        try:result=subprocess.run([executable,'--version'],env=env,capture_output=True,text=True,timeout=15)
        except (OSError,subprocess.SubprocessError):raise RegistryError('installed client version probe unavailable') from None
    match=re.search(r'(\d+)\.\d+\.\d+',result.stdout)
    if result.returncode or not match:raise RegistryError('installed client version probe failed')
    return match.group(0)


def build(spec,destination):
    from .clients import opencode_config
    from .runtime import mcp_command
    validate_spec(spec);destination=local_path(destination)
    doc=resolve([load(p) for p in spec['configs']]);machine_state(spec['ledger'])
    inputs={str(Path(p).resolve()):digest(p) for p in [*spec['configs'],spec['ledger']]}
    source=Path(__file__).parent
    # A reviewed plan cannot silently pick up different adapter code or SDK bytes.
    artifacts=[*source.glob('*.py'),*source.glob('*.mjs'),source/'schema.json']
    sdk=Path(spec['sdk']).expanduser().resolve()
    artifacts += [sdk/'dist/esm'/name for name in ('server/mcp.js','server/stdio.js','client/index.js','client/stdio.js')]
    artifacts.append(sdk.parent.parent/'zod/index.js')
    if any(not p.is_file() for p in artifacts):raise RegistryError('approved installed SDK/source prerequisites missing; install/review locally first')
    inputs.update({str(p):digest(p) for p in artifacts})
    lanes=[]
    for lane in spec['lanes']:
        profile=doc.get('profiles',{}).get(lane['profile'],{})
        if profile.get('harness')!=lane['client'] or profile.get('approvedInstalled') is not True:
            raise RegistryError('operator lanes require matching approvedInstalled profiles')
        binary=Path(lane['executable']).resolve()
        if not binary.is_file():raise RegistryError('pinned local client missing; review and stage an installer locally, never from sync')
        version=version_of(str(binary))
        if lane['client']!='codex' and int(version.split('.')[0])!=lane['opencodeMajor']:
            raise RegistryError('installed version does not match selected OpenCode lane')
        inputs[str(binary)]=digest(binary)
        with lane_env(spec['ledger'],version):
            command=mcp_command(spec['configs'],lane['profile'],spec['sdk'])
            if lane['client']=='codex':
                preview={'mcp_servers':{'capability_registry':{'command':command[0],'args':command[1:],
                         'env':{'CAPREG_MACHINE_STATE':spec['ledger'],'CAPREG_READ_ONLY_CEILING':'1'}}}}
            else:preview=opencode_config(doc,spec['configs'],lane['profile'],spec['sdk'],tool_only=lane['toolOnly'],major=lane['opencodeMajor'])
            runtime_env_config(preview,lane['client'],lane['opencodeMajor'],discovery_env(spec,destination/lane['name']))
            status=report(doc,spec['ledger'],lane['client'])
        lanes.append({**lane,'clientVersion':version,'executableSha256':digest(binary),'preview':preview,
                      'entries':status['entries'],'ready':status['ready'],'destination':str(destination/lane['name']),
                      'integration':('legacy opencode_local only; native Runner is not qualified' if lane['client']=='paperclip'
                                     else 'isolated native client')})
    return {'schemaVersion':1,'owner':spec['owner'],'spec':deepcopy(spec),'destination':str(destination),
            'inputSha256':inputs,'lanes':lanes,'installsSoftware':False,'grantsApproval':False,
            'editsLiveProfiles':False,'exportsCredentials':False}


def plan(spec_path,destination,out):
    if local_path(destination).exists():raise RegistryError('operator destination must be new')
    value=build(read_local(spec_path),destination)
    result=create(out,value)
    return {**result,'lanes':[{'name':r['name'],'version':r['clientVersion'],'ready':r['ready']} for r in value['lanes']],
            'next':'Review the complete local plan; apply with its exact SHA256. No activation or installation is performed.'}


def apply(plan_path,expected):
    import fcntl
    import hashlib
    if digest(plan_path)!=expected:raise RegistryError('review the exact operator plan hash')
    value=read_local(plan_path);root=local_path(value['destination']);root.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=root.parent/('.capreg-operator-'+hashlib.sha256(str(root).encode()).hexdigest()[:16]+'.lock')
    if lock.is_symlink():raise RegistryError('operator lock symlink refused')
    fd=os.open(lock,os.O_CREAT|os.O_RDWR,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RegistryError('operator generation busy; retry after the other operation completes') from None
        return _apply(plan_path,expected)
    finally:os.close(fd)


def _apply(plan_path,expected):
    plan_path=local_path(plan_path)
    if digest(plan_path)!=expected:raise RegistryError('review the exact operator plan hash')
    value=read_local(plan_path)
    rebuilt=build(value['spec'],value['destination'])
    if rebuilt!=value:raise RegistryError('operator inputs, approval/auth readiness, version or preview changed; regenerate plan')
    root=local_path(value['destination']);journal_path=root/'operator.json'
    if root.exists():
        journal=read_local(journal_path)
        if journal.get('planSha256')!=expected:raise RegistryError('existing destination belongs to a different plan')
    else:
        root.mkdir(mode=0o700,parents=True)
        create(root/'plan.json',value)
        journal={'schemaVersion':1,'planSha256':expected,'completed':{},'state':'preparing'}
        create(journal_path,journal)
    for lane in value['lanes']:
        target=root/lane['name']
        if lane['name'] in journal['completed']:
            pins=journal['completed'][lane['name']]
            if any(not (target/name).is_file() or digest(target/name)!=sha for name,sha in pins.items()):
                raise RegistryError('completed generated files changed; preserve them and use a new destination')
            continue
        if target.exists():raise RegistryError('unrecorded partial lane preserved; inspect it and select a new destination')
        doc=resolve([load(p) for p in value['spec']['configs']])
        s=value['spec']
        prepare(doc,s['configs'],s['ledger'],lane['client'],lane['profile'],s['sdk'],lane['executable'],target,lane['toolOnly'],lane['opencodeMajor'],discovery_env(s,target))
        if json.loads((target/'config.preview.json').read_text())!=lane['preview']:
            raise RegistryError('generated preview differs from reviewed plan; no activation performed')
        manifest=json.loads((target/'manifest.json').read_text())
        manifest['operatorLane']=lane['name'];manifest['operatorDirectory']=str(target)
        registry_inputs=set(s['configs'])|{s['ledger']}
        manifest['operatorRuntimePins']={p:sha for p,sha in value['inputSha256'].items() if p not in registry_inputs}
        atomic_json(target/'manifest.json',manifest,digest(target/'manifest.json'))
        journal['completed'][lane['name']]={name:digest(target/name) for name in ('manifest.json','start','config.preview.json','config.diff','status.baseline.json')}
        atomic_json(journal_path,journal,digest(journal_path))
    journal['state']='prepared';atomic_json(journal_path,journal,digest(journal_path))
    return {'state':'prepared','directory':str(root),'lanes':len(journal['completed']),
            'activeProfilesChanged':False,'credentialsExported':False,'machineApprovalsChanged':False}


def audit(directory,proofs=()):
    from .status import client_status
    root=local_path(directory);value=read_local(root/'plan.json');journal=read_local(root/'operator.json')
    if digest(root/'plan.json')!=journal['planSha256']:raise RegistryError('operator plan changed')
    rows=[]
    for lane in value['lanes']:
        target=root/lane['name'];m=read_local(target/'manifest.json')
        try:
            runtime_pins(m)
            status=client_status(target,proofs)
            rows.append({'lane':lane['name'],'client':lane['client'],'version':m['clientVersion'],
                         'integration':lane['integration'],'generated':status['generatedCount'],'verified':status['verifiedCount'],
                         'transportVerified':sum(r.get('transportVerified',False) for r in status['entries']),
                         'blocked':status['blockedCount'],'ignoredProofs':status['ignoredHistoricalStaleOrUnboundProofs'],
                         'start':str(target/'start'),'entries':status['entries']})
        except (RegistryError,OSError,ValueError):
            rows.append({'lane':lane['name'],'state':'unknown','blocker':'client-or-input-drift; inspect and regenerate locally'})
    return {'lanes':rows,'activeProfilesChanged':False,'verificationRequiresFreshBoundProof':True}


def smoke(setup,requests_path,out):
    """Actual MCP transport, fixed safe assertions, no native/model claims."""
    from .runtime import exposed,_minimal_env
    from .status import bind_proof,proof_binding
    import sys
    import shutil
    if local_path(out).exists():raise RegistryError('existing smoke receipt: inspect it before another call')
    setup=local_path(setup);m=read_local(setup/'manifest.json');requests=read_local(requests_path)
    runtime_pins(m)
    if not isinstance(requests,list) or not 1<=len(requests)<=8:raise RegistryError('select one to eight explicit read-only smoke requests')
    doc=resolve([load(p) for p in m['configs']]);before=proof_binding(m)
    with lane_env(m['ledger'],m['clientVersion']):caps=exposed(doc,m['profile'])
    env=_minimal_env();env.update({'CAPREG_MACHINE_STATE':m['ledger'],'CAPREG_CLIENT_VERSION':m['clientVersion'],'CAPREG_READ_ONLY_CEILING':'1'})
    env.update(m.get('runtimeEnvRefs',{}))
    for request in requests:
        if not isinstance(request,dict) or set(request)-{'name','arguments','assertion','expectedSha256','expectedLinked'}:
            raise RegistryError('invalid smoke request shape')
        args=request.get('arguments',{});assertion=request.get('assertion');name=request.get('name')
        if assertion=='catalog-metadata-only':
            if (name!='connector_catalog_search' or not isinstance(args,dict) or set(args)!={'query'}
                    or not re.fullmatch('[a-z0-9_][a-z0-9_-]{0,99}',args['query'])
                    or doc['profiles'][m['profile']].get('catalogAdapters')!=['composio']
                    or request.get('expectedLinked') not in ('unknown','active','unlinked','inactive','revoked','ambiguous')):
                raise RegistryError('catalog smoke needs an opted-in profile, exact toolkit query and expected observed state')
            continue
        entry=caps.get(args.get('id'),{}) if isinstance(args,dict) else {}
        if not entry:raise RegistryError('smoke request is not currently approved for this harness')
        if assertion=='skill-sha256':
            if name!='skill_read' or set(args)!={'id'} or entry['kind']!='skill' or not entry.get('locator','').startswith('file:'):
                raise RegistryError('skill smoke requires an approved installed skill')
            if request.get('expectedSha256')!=digest(entry['locator'][5:]):raise RegistryError('review current skill hash first')
        elif assertion=='git-head':
            if (name!='capability_execute' or set(args)!={'id','operation','inputs'} or args['operation']!='head' or args['inputs']!={}
                    or Path(entry.get('locator','')).name!='git' or entry.get('operations',{}).get('head',{}).get('readOnly') is not True):
                raise RegistryError('CLI smoke supports only an approved fixed read-only Git head operation')
        elif assertion=='mcp-success':
            if (name!='upstream_call' or set(args)!={'id','tool','arguments'} or args['arguments']!={}
                    or entry['kind'] not in ('mcp','connector') or entry.get('readOnly') is not True or args['tool'] not in entry.get('tools',[])):
                raise RegistryError('upstream smoke requires an approved read-only zero-input tool')
            for ref in entry.get('secretRefs',{}).values():
                if ref.startswith('env:') and ref[4:] in os.environ:env[ref[4:]]=os.environ[ref[4:]]
        else:raise RegistryError('unsupported smoke assertion')
    try:
        result=subprocess.run([shutil.which('node') or 'node',str(Path(__file__).with_name('smoke.mjs')),
                               str(setup/'manifest.json'),str(local_path(requests_path)),sys.executable],
                              env=env,capture_output=True,text=True,timeout=40*len(requests)+20)
        data=json.loads(result.stdout)
        if result.returncode:data['verified']=False
    except (OSError,ValueError,subprocess.SubprocessError):
        data={'verified':False,'entries':[],'blocker':'bounded transport check failed; raw diagnostics suppressed'}
    if data.get('verified') is not True or len(data.get('entries',[]))!=len(requests) or proof_binding(m)!=before:
        data['verified']=False
    proof=bind_proof(m,data,'registry-transport');create(out,proof)
    return {'verified':proof['verified'],'scope':'registry-transport','entries':len(proof.get('entries',[])),
            'nativeHarnessVerified':False,'proof':str(out)}
