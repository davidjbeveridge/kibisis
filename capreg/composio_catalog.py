"""Read-only Composio metadata discovery. No sessions, grants or tool execution.

Provider payloads and identity/account IDs never leave the in-memory reducer.
Portable registry fragments contain only public catalog metadata and a vault ref.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .core import RegistryError, canonical, validate

API = 'https://backend.composio.dev/api/v3.1'
PUBLIC = 'https://docs.composio.dev/toolkits.md'
VAULT_REF = 'secret://bitwarden/kibisis/composio-api-key'
SLUG = re.compile(r'[a-z0-9_][a-z0-9_-]{0,99}')
LINK_STATES = ('unknown','active','inactive','revoked','ambiguous','unlinked')
BLOCKERS = frozenset(('endpoint-not-approved','response-bound','unauthorized','insufficient-scope','rate-limited','http-failed',
    'transport-unavailable','public-catalog-format','public-catalog-bound','binding-unavailable','project-identity-mapping-required',
    'project-key-required','route-not-approved','partial-results','unpermitted-catalog-scope','identity-scope-mismatch',
    'project-scope-mismatch','shared-account-not-approved','unknown-account-status','invalid-sanitized-state',
    'vault-unavailable','vault-locked','vault-item-unavailable','vault-field-unavailable','public-catalog-only',
    'credential-binding-changed','stale-observation','protected-binding-required','protected-session-file-unavailable',
    'toolkit-not-in-public-catalog','vault-item-lookup-denied','vault-item-not-found','vault-item-ambiguous'))
BLOCKERS=BLOCKERS|{'vault-field-missing','vault-field-ambiguous','vault-field-not-concealed','vault-field-empty','consumer-credential-not-platform-project'}


class DiscoveryBlocked(RegistryError):
    """Only fixed category codes may leave the transport/credential layer."""
    def __init__(self, code):
        self.code = code
        super().__init__('Composio metadata discovery blocked: '+code)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):return None


def get_bytes(url, headers=None):
    parsed=urllib.parse.urlsplit(url)
    allowed=(parsed.scheme=='https' and parsed.netloc=='backend.composio.dev'
             and parsed.path in ('/api/v3.1/toolkits','/api/v3.1/connected_accounts') and not parsed.fragment)
    query=urllib.parse.parse_qs(parsed.query)
    keys={'limit','cursor','type','sort_by','include_deprecated'} if parsed.path.endswith('/toolkits') else {'limit','cursor','user_ids','account_type','toolkit_slugs'}
    allowed=allowed and set(query)<=keys and all(len(v)==1 for v in query.values())
    if url != PUBLIC and not allowed:
        raise DiscoveryBlocked('endpoint-not-approved')
    if url==PUBLIC and headers:raise DiscoveryBlocked('endpoint-not-approved')
    request=urllib.request.Request(url,headers=headers or {},method='GET')
    try:
        with urllib.request.build_opener(NoRedirect).open(request,timeout=25) as response:
            data=response.read(4_000_001)
            if len(data)>4_000_000:raise DiscoveryBlocked('response-bound')
            return data
    except urllib.error.HTTPError as error:
        raise DiscoveryBlocked({401:'unauthorized',403:'insufficient-scope',429:'rate-limited'}.get(error.code,'http-failed')) from None
    except (OSError,ValueError):raise DiscoveryBlocked('transport-unavailable') from None


def public_catalog(fetch=get_bytes):
    """Parse the official public table; never copy descriptions or tool bodies."""
    try:text=fetch(PUBLIC).decode('utf8')
    except DiscoveryBlocked:raise
    except (UnicodeError,ValueError):raise DiscoveryBlocked('public-catalog-format') from None
    expected=re.search(r'Composio supports \*{0,2}(\d+)\*{0,2} toolkits',text)
    if not expected:raise DiscoveryBlocked('public-catalog-format')
    rows={};duplicate=False
    pattern=re.compile(r'^\|\s+\[[^\n]+\]\(/toolkits/([a-z0-9_-]+)\.md\)\s+\|\s+`([A-Z0-9_-]+)`\s+\|\s+(\d+)\s+\|\s+(\d+)\s+\|',re.M)
    for match in pattern.finditer(text):
        slug,wire,tools,triggers=match.groups()
        if not SLUG.fullmatch(slug) or wire.lower()!=slug or int(tools)>100000 or int(triggers)>100000:
            raise DiscoveryBlocked('public-catalog-format')
        if slug in rows:duplicate=True
        rows[slug]={'toolkit':slug,'toolCount':int(tools),'catalogAvailable':True}
    if not rows or len(rows)>5000:raise DiscoveryBlocked('public-catalog-bound')
    return rows,not duplicate and len(rows)==int(expected.group(1))


def binding_config(path):
    """Machine-only identity mapping, supplied by the owner rather than guessed."""
    from .managed import local_path
    path=local_path(path)
    try:value=json.loads(path.read_text())
    except (OSError,ValueError):raise DiscoveryBlocked('binding-unavailable') from None
    required={'schemaVersion','credentialKind','projectRef','projectId','userId','reviewedBy','vaultRef'}
    if (not isinstance(value,dict) or set(value)!=required or value['schemaVersion']!=1 or value['credentialKind']!='project'
            or value['vaultRef']!=VAULT_REF or not isinstance(value['projectRef'],str) or not SLUG.fullmatch(value['projectRef'])
            or not isinstance(value['reviewedBy'],str) or not value['reviewedBy'].strip()
            or any(not isinstance(value[k],str) or not 1<=len(value[k])<=200 or any(c.isspace() for c in value[k]) for k in ('projectId','userId'))):
        raise DiscoveryBlocked('project-identity-mapping-required')
    return value


def scope_digest(binding, revision):
    # Local state only. Never included in the portable layer or tool output.
    return hashlib.sha256(canonical({'binding':binding,'vaultRevision':revision,'endpoint':API}).encode()).hexdigest()


class ProjectMetadata:
    def __init__(self,binding,key,fetch=get_bytes):
        if not key or binding['credentialKind']!='project':raise DiscoveryBlocked('project-key-required')
        if credential_family(key)=='consumer-connect':raise DiscoveryBlocked('consumer-credential-not-platform-project')
        self.binding=binding;self.key=key;self.fetch=fetch

    def pages(self,kind,toolkit=None):
        if kind not in ('toolkits','connected_accounts'):raise DiscoveryBlocked('route-not-approved')
        cursor=None;seen=set();items=[]
        for page in range(100):
            params={'limit':'100'}
            if kind=='toolkits':params.update({'type':'native','sort_by':'alphabetically','include_deprecated':'false'})
            else:params.update({'user_ids':self.binding['userId'],'account_type':'PRIVATE'})
            if kind=='connected_accounts' and toolkit:params['toolkit_slugs']=toolkit
            if cursor:params['cursor']=cursor
            try:
                raw=self.fetch(API+'/'+kind+'?'+urllib.parse.urlencode(params),{'x-api-key':self.key,'Accept':'application/json'})
                value=json.loads(raw)
                if not isinstance(value,dict) or not isinstance(value.get('items'),list) or 'next_cursor' not in value:raise DiscoveryBlocked('partial-results')
                if len(value['items'])>100 or len(items)+len(value['items'])>10000:raise DiscoveryBlocked('response-bound')
                items.extend(value['items']);next_cursor=value.get('next_cursor')
                if next_cursor is None or next_cursor=='':
                    pages=value.get('total_pages');current=value.get('current_page')
                    if pages is not None and (not isinstance(pages,int) or not isinstance(current,int) or current<pages):
                        raise DiscoveryBlocked('partial-results')
                    count=value.get('total_items')
                    if count is not None and (not isinstance(count,int) or count!=len(items)):raise DiscoveryBlocked('partial-results')
                    return items
                if not isinstance(next_cursor,str) or len(next_cursor)>2048 or next_cursor in seen:raise DiscoveryBlocked('partial-results')
                seen.add(next_cursor);cursor=next_cursor
            except DiscoveryBlocked:raise
            except (ValueError,TypeError,KeyError):raise DiscoveryBlocked('partial-results') from None
        raise DiscoveryBlocked('partial-results')

    def reduce(self,public,toolkit=None):
        if toolkit is not None and toolkit not in public:raise DiscoveryBlocked('toolkit-not-in-public-catalog')
        toolkits=self.pages('toolkits');accounts=self.pages('connected_accounts',toolkit)
        present=set()
        for row in toolkits:
            if not isinstance(row,dict) or not isinstance(row.get('slug'),str):raise DiscoveryBlocked('partial-results')
            slug=row['slug'].lower()
            if slug not in public or row.get('type','native')!='native':raise DiscoveryBlocked('unpermitted-catalog-scope')
            present.add(slug)
        grouped={}
        for row in accounts:
            if not isinstance(row,dict) or row.get('user_id')!=self.binding['userId']:
                raise DiscoveryBlocked('identity-scope-mismatch')
            if row.get('project_id',self.binding['projectId'])!=self.binding['projectId']:
                raise DiscoveryBlocked('project-scope-mismatch')
            if any(not isinstance(row.get(k,{}),dict) for k in ('experimental','toolkit','auth_config')):
                raise DiscoveryBlocked('partial-results')
            if row.get('experimental',{}).get('account_type','PRIVATE')!='PRIVATE':raise DiscoveryBlocked('shared-account-not-approved')
            slug=row.get('toolkit',{}).get('slug','')
            if not isinstance(slug,str):raise DiscoveryBlocked('partial-results')
            slug=slug.lower()
            if toolkit and slug!=toolkit:raise DiscoveryBlocked('identity-scope-mismatch')
            if slug not in present:raise DiscoveryBlocked('partial-results')
            status=row.get('status')
            if status not in ('ACTIVE','INACTIVE','REVOKED','EXPIRED','FAILED','INITIALIZING','INITIATED'):
                raise DiscoveryBlocked('unknown-account-status')
            if row.get('is_disabled') is True or row.get('auth_config',{}).get('is_disabled') is True:status='INACTIVE'
            grouped.setdefault(slug,[]).append(status)
        states={}
        for slug in public:
            if toolkit and slug!=toolkit:continue
            values=grouped.get(slug,[])
            if slug not in present:state='unknown'
            elif not values:state='unlinked'
            elif len(values)>1:state='ambiguous'  # No account selection/fallback from discovery.
            elif values[0]=='ACTIVE':state='active'
            elif values[0]=='REVOKED':state='revoked'
            elif values[0] in ('INITIALIZING','INITIATED'):state='unknown'
            else:state='inactive'
            states[slug]={'projectAvailable':slug in present,'linked':state}
        return states


def snapshot(public,complete,states=None,blocker=None,context=None,now=None):
    now=time.time() if now is None else now
    rows={}
    for slug,row in public.items():
        rows[slug]={**row,'catalogAvailable':bool(complete),'projectAvailable':None,'linked':'unknown'}
        if complete and states is not None:rows[slug].update(states[slug])
    return {'schemaVersion':1,'observedAt':int(now),'expiresAt':int(now)+900,'catalogComplete':bool(complete),
            'accountsComplete':complete and states is not None,'blocker':blocker,
            'scopeDigest':context,'entries':rows}


def catalog_entry(slug, available, count, expires):
    return {'kind':'connector','title':'Composio '+slug,'portability':'portable',
            'enabled':False,'provenance':{'source':'official-composio-public-catalog','method':'read-only-catalog-projection'},
            'secretRefs':{'apiKey':VAULT_REF},'connectorService':slug,
            'catalog':{'adapter':'composio','toolkit':slug,'available':available,'toolCount':count,'expiresAt':expires},
            'omissions':[{'field':'execution','action':'Catalog metadata only; linking, local approval and harness execution qualification are separate.'}]}


def validate_entry(ident,entry):
    cat=entry['catalog'];slug=cat['toolkit']
    if (ident!='connector.composio.'+slug or not 0<=cat['toolCount']<=100000 or cat['expiresAt']<0
            or entry!=catalog_entry(slug,cat['available'],cat['toolCount'],cat['expiresAt'])):
        raise RegistryError('catalog entries must remain exact sanitized metadata-only projections')


def validate_state(state):
    try:
        if set(state)!={'schemaVersion','observedAt','expiresAt','catalogComplete','accountsComplete','blocker','scopeDigest','entries'}:raise ValueError
        if (state['schemaVersion']!=1 or type(state['observedAt']) is not int or type(state['expiresAt']) is not int
                or state['observedAt']<0 or state['expiresAt']!=state['observedAt']+900
                or type(state['catalogComplete']) is not bool or type(state['accountsComplete']) is not bool
                or not isinstance(state['entries'],dict) or len(state['entries'])>5000):raise ValueError
        if state['blocker'] is not None and state['blocker'] not in BLOCKERS:raise ValueError
        if state['scopeDigest'] is not None and not re.fullmatch('[a-f0-9]{64}',state['scopeDigest']):raise ValueError
        for slug,row in state['entries'].items():
            if (not SLUG.fullmatch(slug) or set(row)!={'toolkit','toolCount','catalogAvailable','projectAvailable','linked'}
                    or row['toolkit']!=slug or type(row['toolCount']) is not int or not 0<=row['toolCount']<=100000
                    or type(row['catalogAvailable']) is not bool or row['linked'] not in LINK_STATES
                    or (row['projectAvailable'] is not None and type(row['projectAvailable']) is not bool)):raise ValueError
    except (ValueError,TypeError,KeyError,AttributeError):raise DiscoveryBlocked('invalid-sanitized-state') from None
    return state


def portable_layer(state,now=None):
    """Positive account states, scope digests and binding IDs never synchronize."""
    validate_state(state)
    now=time.time() if now is None else now;fresh=state['observedAt']<=now<=state['expiresAt']
    caps={}
    for slug,row in sorted(state['entries'].items()):
        if not SLUG.fullmatch(slug):raise DiscoveryBlocked('invalid-sanitized-state')
        caps['connector.composio.'+slug]=catalog_entry(slug,bool(row['catalogAvailable'] and fresh and state['catalogComplete']),row['toolCount'],state['expiresAt'])
    return validate({'schemaVersion':1,'layer':'global','capabilities':caps})


def local_view(state,binding=None,revision=None,auth_available=False,now=None):
    validate_state(state)
    now=time.time() if now is None else now
    trusted=(auth_available and binding is not None and revision is not None and state['scopeDigest']==scope_digest(binding,revision)
             and state['accountsComplete'] and state['catalogComplete'] and state['observedAt']<=now<=state['expiresAt'])
    return [{'toolkit':slug,'catalogAvailable':bool(row['catalogAvailable'] and state['catalogComplete'] and state['observedAt']<=now<=state['expiresAt']),
             'projectAvailable':row['projectAvailable'] if trusted else None,'linked':row['linked'] if trusted else 'unknown',
             'approvedEnabled':False,'verifiedForHarness':False,'executionAdvertised':False}
            for slug,row in sorted(state['entries'].items())]


def search(doc,profile,query='',local_rows=None,observation_blocker=None):
    if doc['profiles'][profile].get('catalogAdapters')!=['composio']:
        raise RegistryError('profile has not opted into the Composio metadata catalog')
    if not isinstance(query,str) or len(query)>200:raise RegistryError('invalid catalog query')
    from .runtime import exposed
    caps=exposed(doc,profile);observations={r['toolkit']:r for r in local_rows or []};result=[]
    catalogs={}
    for ident,entry in doc['capabilities'].items():
        cat=entry.get('catalog',{})
        if cat.get('adapter')=='composio':catalogs[cat['toolkit']]={'id':ident,'available':cat['available'] and time.time()<=cat['expiresAt']}
    # A local public snapshot can advertise metadata without editing/syncing the
    # desired global registry. These locators never enter execution exposure.
    for slug,row in observations.items():
        if SLUG.fullmatch(slug) and type(row.get('catalogAvailable')) is bool:
            catalogs[slug]={'id':'connector.composio.'+slug,'available':row['catalogAvailable']}
    for slug,cat in sorted(catalogs.items()):
        if query.lower() not in slug:continue
        ident=cat['id']
        native=sorted(k for k,e in caps.items() if e.get('connectorService')==slug and not e.get('catalog')
                      and e['kind'] in ('mcp','connector') and not e.get('omissions') and e.get('availability')!='missing'
                      and (e.get('command') or e.get('url')))
        observation=observations.get(slug,{})
        result.append(agent_view({'toolkit':slug,'catalogRoute':ident,'catalogAvailable':cat['available'],
                       'linked':observation.get('linked','unknown'),'approvedEnabled':False,'verifiedForHarness':False,
                       'preferredRoute':native[0] if len(native)==1 else None,'nativeCandidates':native,
                       'selectionRequired':len(native)>1,'fallbackRoute':ident,'executionAdvertised':False,
                       'observationBlocker':observation_blocker,
                       'actionableRoutes':[_route_qualification(doc,profile,k,caps[k]) for k in native]}))
    return {'connectors':result[:100],'matchesCount':len(result),'truncated':len(result)>100,
            'metadataOnly':True,'automaticLinking':False,'observationBlocker':observation_blocker,
            'accountDiscoveryState':'unknown' if observation_blocker else 'observed'}


def runtime_observations():
    """Optional local protected binding; no provider requests or sync metadata."""
    state=os.environ.get('CAPREG_COMPOSIO_STATE');binding=os.environ.get('CAPREG_COMPOSIO_BINDING')
    if not state and not binding:return [],'protected-binding-required'
    if not state:return [],'project-identity-mapping-required'
    try:
        result=status(state,binding,os.environ.get('CAPREG_COMPOSIO_SESSION_FILE'))
        return result['connectors'],result['blocker'] if binding else 'project-identity-mapping-required'
    except (RegistryError,OSError,ValueError):return [],'invalid-sanitized-state'


def _route_qualification(doc,profile,ident,entry):
    """A native route's qualifications remain separate from Composio linkage."""
    approved=doc['profiles'][profile].get('approvedInstalled') is True
    verified=False;setup=os.environ.get('CAPREG_CLIENT_SETUP')
    if approved and setup:
        try:
            from .operator import read_local
            from .status import current_proof
            from .core import load,resolve
            from .managed import fingerprint,runtime_pins
            m=read_local(Path(setup)/'manifest.json');runtime_pins(m)
            if m['client']!=doc['profiles'][profile]['harness'] or m['profile']!=profile or resolve([load(p) for p in m['configs']])!=doc:
                raise RegistryError('harness identity/configuration mismatch')
            report=read_local(Path(setup)/'status.json')
            row=next(r for r in report['entries'] if r['id']==ident and r['entrySha256']==fingerprint(entry))
            for evidence in row.get('evidence',[]):
                proof=read_local(evidence['path'])
                if (current_proof(proof,m) and proof.get('verified') is True and
                        proof.get('verificationScope') in ('native-harness','native-session')):
                    verified=any(r.get('id')==ident and r.get('verified') is True for r in proof.get('entries',[]))
                    if verified:break
        except (RegistryError,OSError,ValueError,KeyError,StopIteration,TypeError):verified=False
    return {'id':ident,'approvedEnabled':approved,'verifiedForHarness':verified,
            'callability':'verified-native-route' if verified else 'approved-native-route-needs-fresh-proof' if approved else 'approval-unknown',
            'doesNotEstablishComposioLink':True}


def vault_credential(session_file=None):
    """Only the existing approved Bitwarden binding and one exact item/field.

    No shell, broad list, interactive unlock, environment export, or raw error.
    The value lives solely in Python memory and the HTTPS request header.
    """
    import subprocess
    import tomllib
    try:
        # A protected owner-supplied runtime binding works without any Codex
        # installation. Never mix a partial environment with another identity.
        if session_file:
            import stat
            from .managed import local_path
            path=local_path(session_file)
            info=path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077 or info.st_size>16384:
                raise DiscoveryBlocked('protected-session-file-unavailable')
            session=path.read_text().strip()
            if not session or any(ch.isspace() for ch in session):raise DiscoveryBlocked('protected-session-file-unavailable')
            executable=os.environ.get('BW_CLI_PATH')
            if not executable:
                config=tomllib.loads((Path.home()/'.codex/config.toml').read_text())
                choices=[v.get('env',{}).get('BW_CLI_PATH') for k,v in config.get('mcp_servers',{}).items() if 'bitwarden' in k.lower()]
                choices=[v for v in choices if v]
                if len(choices)!=1:raise DiscoveryBlocked('vault-unavailable')
                executable=choices[0]
            approved={'BW_CLI_PATH':executable,'BW_SESSION':session}
        elif os.environ.get('BW_CLI_PATH') or os.environ.get('BW_SESSION'):
            if not os.environ.get('BW_CLI_PATH') or not os.environ.get('BW_SESSION'):
                raise DiscoveryBlocked('vault-unavailable')
            approved={k:os.environ[k] for k in ('BW_CLI_PATH','BW_SESSION')}
        else:
            config=tomllib.loads((Path.home()/'.codex/config.toml').read_text())
            bindings=[v.get('env',{}) for k,v in config.get('mcp_servers',{}).items() if 'bitwarden' in k.lower()]
            bindings=[v for v in bindings if v.get('BW_CLI_PATH') and v.get('BW_SESSION')]
            if len(bindings)!=1:raise DiscoveryBlocked('vault-unavailable')
            approved=bindings[0]
        executable=Path(approved['BW_CLI_PATH']).expanduser()
        if not executable.is_absolute() or not executable.is_file():raise DiscoveryBlocked('vault-unavailable')
        env={k:os.environ[k] for k in ('PATH','HOME','LANG','LC_ALL','TMPDIR') if k in os.environ}
        env['BW_SESSION']=approved['BW_SESSION']
        def read(args):
            result=subprocess.run([str(executable),*args],env=env,capture_output=True,text=True,timeout=25)
            if result.returncode:
                # Classify locally; never echo a CLI message or provider payload.
                category='vault-unavailable'
                if args[:2]==['get','item']:
                    message=(result.stderr+' '+result.stdout).lower()
                    category='vault-item-unavailable'
                    if 'more than one' in message or 'multiple' in message:category='vault-item-ambiguous'
                    elif 'not found' in message or 'no item' in message:category='vault-item-not-found'
                    elif 'denied' in message or 'forbidden' in message:category='vault-item-lookup-denied'
                    elif 'locked' in message:category='vault-locked'
                raise DiscoveryBlocked(category)
            if len(result.stdout)>1_000_000:raise DiscoveryBlocked('vault-unavailable')
            return json.loads(result.stdout)
        if read(['status']).get('status')!='unlocked':raise DiscoveryBlocked('vault-locked')
        item=read(['get','item','Kibisis Composio API'])
        if item.get('name')!='Kibisis Composio API' or item.get('deletedDate'):
            raise DiscoveryBlocked('vault-item-unavailable')
        fields=[f for f in item.get('fields',[]) if f.get('name')=='COMPOSIO_API_KEY']
        if not fields:raise DiscoveryBlocked('vault-field-missing')
        if len(fields)!=1:raise DiscoveryBlocked('vault-field-ambiguous')
        if fields[0].get('type')!=1:raise DiscoveryBlocked('vault-field-not-concealed')
        if not isinstance(fields[0].get('value'),str) or not fields[0]['value'].strip():raise DiscoveryBlocked('vault-field-empty')
        revision=item.get('revisionDate')
        if not isinstance(revision,str) or not re.fullmatch(r'[0-9TZ:.+-]{10,40}',revision):
            raise DiscoveryBlocked('vault-item-unavailable')
        return fields[0]['value'],revision
    except DiscoveryBlocked:raise
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError):
        raise DiscoveryBlocked('vault-unavailable') from None


def credential_family(value):
    # Publicly documented families only; never return any part of the value.
    return 'consumer-connect' if value.startswith('ck_') else 'platform-project' if value.startswith('ak_') else 'unclassified'


def vault_check(session_file=None):
    try:
        key,revision=vault_credential(session_file);family=credential_family(key);del key,revision
        return {'credentialResolved':True,'credentialFamily':family,'providerRequests':0,'linked':'unknown'}
    except DiscoveryBlocked as error:
        return {'credentialResolved':False,'blocker':error.code,'providerRequests':0,'linked':'unknown'}


def agent_view(row, *, approved=False, verified=False):
    """Presentation only; qualification inputs never create an execution grant.

    Catalog callers supply neither approval nor proof. The explicit inputs let
    local harness reports display separately established qualifications; examples
    with these flags are fixtures, not evidence of live Reddit qualification.
    """
    linked=row['linked'];active=linked=='active'
    approved=active and approved is True;verified=approved and verified is True
    if linked=='unknown':stage='unknown'
    elif linked=='unlinked':stage='supported-unlinked'
    elif not active:stage='linked-unavailable'
    elif verified:stage='harness-verified'
    elif approved:stage='approved-unverified'
    else:stage='linked-not-ready'
    reason=('no-matching-account-in-reviewed-project-user' if linked=='unlinked' else
            'active-account-detected' if active else 'account-state-unknown' if linked=='unknown' else linked)
    return {**row,'agentState':stage,'accountObservation':reason,'selectedScopeOnly':True,
            'approvedEnabled':approved,'verifiedForHarness':verified,'executionAdvertised':False}


def check_toolkit(toolkit='reddit',binding_path=None,session_file=None):
    """Fresh scoped detection, one toolkit, sanitized output, no state writes.

    Never interpret an empty selected project/user result as absence in Composio
    Connect or any other identity. There is no identity enumeration or fallback.
    """
    if not isinstance(toolkit,str) or not SLUG.fullmatch(toolkit):raise RegistryError('invalid toolkit slug')
    binding_path=binding_path or Path.home()/'.local/share/capability-registry/composio/binding.json'
    row={'toolkit':toolkit,'catalogAvailable':False,'projectAvailable':None,'linked':'unknown',
         'approvedEnabled':False,'verifiedForHarness':False,'executionAdvertised':False}
    blocker=None;binding_ok=False;observed=False
    try:
        public,complete=public_catalog()
        if not complete:raise DiscoveryBlocked('partial-results')
        if toolkit not in public:raise DiscoveryBlocked('toolkit-not-in-public-catalog')
        row['catalogAvailable']=True
        binding=binding_config(binding_path);binding_ok=True
        key,revision=vault_credential(session_file)
        states=ProjectMetadata(binding,key).reduce(public,toolkit)
        state=snapshot({toolkit:public[toolkit]},True,states,context=scope_digest(binding,revision))
        row=local_view(state,binding,revision,True)[0];observed=True
    except DiscoveryBlocked as error:blocker=error.code
    return {'connector':agent_view(row),'blocker':blocker,'bindingConfigured':binding_ok,
            'accountsObserved':observed,'consumerContextVerified':False,'metadataOnly':True,
            'upstreamCalls':0,'hostedSessions':0}


def read_state(path):
    from .managed import local_path
    try:return validate_state(json.loads(local_path(path).read_text()))
    except (OSError,ValueError) as error:
        if isinstance(error,DiscoveryBlocked):raise
        raise DiscoveryBlocked('invalid-sanitized-state') from None


def refresh(state_path,out,binding_path=None,accounts=False,expected=None,session_file=None):
    """Create a reviewable portable fragment and replace only local observations.

    Existing state requires a compare hash; outputs must be new. Authentication
    failure replaces prior positives with unknown, never silently retains them.
    """
    from .managed import local_path
    from .operations import atomic_json,digest
    from .importers import checked_path
    state_path=local_path(state_path);out=checked_path(out)
    if out.exists() or out.is_symlink():raise RegistryError('catalog preview output must be new')
    if not state_path.parent.is_dir() or not out.parent.is_dir():raise RegistryError('create explicit output directories first')
    if state_path.exists() and (not expected or digest(state_path)!=expected):raise RegistryError('review existing local state hash before refresh')
    if binding_path and not accounts:raise RegistryError('binding requires explicit --accounts metadata consent')
    previous=read_state(state_path) if state_path.exists() else None
    blocker='public-catalog-only';states=None;context=None
    try:
        public,complete=public_catalog()
        if not complete:blocker='partial-results'
    except DiscoveryBlocked as error:
        if not previous:raise
        public={slug:{k:row[k] for k in ('toolkit','toolCount','catalogAvailable')} for slug,row in previous['entries'].items()}
        complete=False;blocker=error.code
    if accounts and complete:
        try:
            if not binding_path:raise DiscoveryBlocked('project-identity-mapping-required')
            binding=binding_config(binding_path)
            key,revision=vault_credential(session_file)
            states=ProjectMetadata(binding,key).reduce(public)
            context=scope_digest(binding,revision);blocker=None
        except DiscoveryBlocked as error:blocker=error.code
    state=snapshot(public,complete,states,blocker,context)
    fragment=portable_layer(state)
    # The preview is safe to sync; local state has no credential/identity payloads.
    # Write preview first; it is never an installed or exposed configuration.
    with open(out,'x',opener=lambda p,f:os.open(p,f,0o600)) as stream:stream.write(canonical(fragment))
    result=atomic_json(state_path,state,expected)
    return {'catalogEntries':len(fragment['capabilities']),'catalogComplete':complete,'accountsComplete':state['accountsComplete'],
            'blocker':blocker,'metadataOnly':True,'executionAdvertised':False,'portablePreview':str(out),'localState':result}


def status(state_path,binding_path=None,session_file=None):
    state=read_state(state_path);binding=None;revision=None;available=False;blocker=state['blocker']
    if binding_path:
        try:
            binding=binding_config(binding_path)
            key,revision=vault_credential(session_file);available=True;del key
        except DiscoveryBlocked as error:blocker=error.code
    if available and state['scopeDigest']!=scope_digest(binding,revision):blocker='credential-binding-changed'
    elif blocker is None and not state['observedAt']<=time.time()<=state['expiresAt']:blocker='stale-observation'
    elif blocker is None and state['accountsComplete'] and not binding_path:blocker='protected-binding-required'
    rows=[agent_view(row) for row in local_view(state,binding,revision,available)]
    return {'connectors':rows,'blocker':blocker,'metadataOnly':True,'observationExpiresAt':state['expiresAt']}
