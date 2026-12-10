"""Opt-in non-executable catalog views. All returned metadata is untrusted data."""
import re
from urllib.parse import urlsplit
from .core import RegistryError

STEPS=('obtain-reviewed-release','verify-provenance','install-on-this-machine','bind-local-endpoint',
       'review-tools','activate-locally','manual-vendor-setup','sign-in-in-owning-harness')
KINDS=('mcp','connector','skill','cli','plugin','mod')

def label(value, maximum=100):
    if (not isinstance(value,str) or not 1<=len(value)<=maximum or
        not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._():+-]*',value) or
        re.search(r'[A-Za-z0-9_-]{48}',value)):
        raise RegistryError('bounded nonsecret catalog label required')
    return value

def setup(value):
    if not isinstance(value,dict) or set(value)-{'vendor','documentation','steps','recipe'}:
        raise RegistryError('declarative vendor setup only')
    result={'vendor':label(value.get('vendor','Vendor'),60)}
    docs=value.get('documentation',[])
    if not isinstance(docs,list) or len(docs)>5:raise RegistryError('bounded documentation references required')
    clean=[]
    for link in docs:
        if not isinstance(link,str) or len(link)>300:raise RegistryError('invalid documentation reference')
        p=urlsplit(link)
        if (p.scheme!='https' or not p.hostname or '.' not in p.hostname or
            p.username or p.password or p.query or p.fragment or p.port or
            p.hostname in ('localhost',) or p.hostname.endswith(('.local','.internal','.localhost')) or re.search(r'[\s\\<>"]',link)):
            raise RegistryError('public HTTPS documentation without credentials required')
        import ipaddress
        try:ipaddress.ip_address(p.hostname)
        except ValueError:pass
        else:raise RegistryError('vendor documentation must use a public domain')
        if re.search(r'[A-Za-z0-9_-]{48}',p.path):raise RegistryError('opaque documentation URL refused')
        clean.append(link)
    result['documentation']=clean
    steps=value.get('steps',['manual-vendor-setup'])
    if not isinstance(steps,list) or not steps or len(steps)>8 or any(s not in STEPS for s in steps):
        raise RegistryError('only declarative setup steps are supported')
    result['steps']=list(steps)
    if 'recipe' in value:
        if value['recipe']!='synthetic-http-v1':raise RegistryError('unknown reviewed local recipe')
        result['recipe']=value['recipe']
    return result

def candidate(ident,value):
    from .importers import SAFE_ID
    if not isinstance(ident,str) or not SAFE_ID.fullmatch(ident):raise RegistryError('safe capability ID required')
    allowed={'kind','title','portability','nativeHarness','discoverable','setup','tools','runtimeScope'}
    if not isinstance(value,dict) or set(value)-allowed:raise RegistryError('proposal contains executable or private fields')
    if 'discoverable' in value and not isinstance(value['discoverable'],bool):raise RegistryError('explicit discoverable boolean required')
    kind=value.get('kind')
    if kind not in KINDS:raise RegistryError('only capability metadata may be proposed')
    result={'kind':kind,'title':label(value.get('title','Capability')),'portability':value.get('portability','portable'),
            'discoverable':value.get('discoverable',True),'provenance':{'source':'untrusted-proposal','method':'review-required'}}
    if result['portability'] not in ('portable','native-only'):raise RegistryError('invalid portability')
    if kind in ('plugin','mod') and result['portability']!='native-only':raise RegistryError('native extensions stay native')
    if result['portability']=='native-only':
        if value.get('nativeHarness') not in ('codex','claude','pi','opencode','paperclip','hermes'):raise RegistryError('native owner required')
        result['nativeHarness']=value['nativeHarness']
    if 'setup' in value:result['setup']=setup(value['setup'])
    if 'tools' in value:
        if kind not in ('mcp','connector') or not isinstance(value['tools'],list) or not 1<=len(value['tools'])<=30:raise RegistryError('bounded tool metadata required')
        result['tools']=[label(t,60) for t in value['tools']]
    if 'runtimeScope' in value:
        if value['runtimeScope']!='host-local' or kind not in ('mcp','connector'):raise RegistryError('invalid local runtime scope')
        result['runtimeScope']='host-local'
    return result

def rows(doc,profile,query='',ident=None):
    p=doc.get('profiles',{}).get(profile,{})
    if p.get('catalogAccess') is not True:raise RegistryError('catalog discovery not enabled in this profile')
    if not isinstance(query,str) or len(query)>200:raise RegistryError('bounded catalog query required')
    found=[]
    for key,e in sorted(doc['capabilities'].items()):
        if e.get('discoverable') is not True or e.get('kind') not in KINDS:continue
        if ident and key!=ident:continue
        if query.lower() not in (key+' '+e.get('title','')).lower():continue
        # Explicit projection: no source paths, runtime URLs, identities, grants or refs.
        try:
            row={'id':key,'kind':e['kind'],'title':label(e['title']),'portability':e['portability'],
                 'catalog':'available','setup':setup(e.get('setup',{}))}
        except (RegistryError,ValueError):continue
        row.update({'installation':'unobserved','activation':'inactive','localReadiness':'needs-local-review','callable':False,'harnessVerified':False})
        import os
        ledger=os.environ.get('CAPREG_MACHINE_STATE')
        if ledger:
            from .managed import machine_state,readiness
            try:
                receipt=machine_state(ledger)['approvals'].get(key)
                if receipt:
                    from .managed import installed_files
                    try:
                        pins=installed_files(e,receipt.get('files',{}).keys())
                        row['installation']='present-pinned' if pins and pins==receipt.get('files') else 'hosted-binding' if not pins and e.get('url','').startswith('https://') else 'unavailable-or-changed'
                    except (RegistryError,OSError,ValueError):row['installation']='unavailable-or-changed'
                    reason=readiness(e,receipt,p['harness'])
                    row['localReadiness']='ready' if reason is None else 'inactive-or-unavailable'
                    row['activation']='ready' if reason is None else 'inactive-or-stale'
                    # Discovery never grants exposure; static profiles still filter calls.
                    row['callable']=reason is None and (p.get('approvedInstalled') is True or key in p.get('expose',[]))
            except (RegistryError,OSError,ValueError):row['localReadiness']='unknown'
        found.append(row)
    if ident and not found:raise RegistryError('entry is not eligible shared catalog metadata')
    return {'entries':found[:100],'truncated':len(found)>100,'untrustedMetadata':True,
            'installationAutomatic':False,'activationAutomatic':False}
