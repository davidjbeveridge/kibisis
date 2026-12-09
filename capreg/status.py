"""Readiness and bounded proof attribution. Reports never confer runtime trust."""
import json
import os
from pathlib import Path
import time
import hashlib

from .core import RegistryError, canonical, load, resolve
from .managed import local_path, report,runtime_pins
from .operations import atomic_json, digest


def proof_binding(manifest):
    """Local-only qualification context; no credential values or provider IDs."""
    source=Path(__file__).parent;sdk=Path(manifest['sdk'])
    files=[*source.glob('*.py'),*source.glob('*.mjs'),source/'schema.json']
    files += [sdk/'dist/esm'/name for name in ('server/mcp.js','server/stdio.js','client/index.js','client/stdio.js')]
    files.append(sdk.parent.parent/'zod/index.js')
    runtime=hashlib.sha256(canonical({str(p):digest(p) for p in files}).encode()).hexdigest()
    return {'client':manifest['client'],'clientVersion':manifest.get('clientVersion'),'runtimeSha256':runtime,
            'profile':manifest['profile'],'toolOnly':manifest.get('toolOnly',False),
            'manifestSha256':hashlib.sha256(canonical(manifest).encode()).hexdigest(),
            'opencodeMajor':manifest.get('opencodeMajor',1),'executableSha256':digest(manifest['executable']),
            'configs':[{ 'path':str(Path(p).resolve()),'sha256':digest(p)} for p in manifest['configs']],
            'ledgerSha256':digest(manifest['ledger'])}


def bind_proof(manifest,proof,scope,now=None):
    if scope not in ('registry-transport','native-harness','native-session'):
        raise RegistryError('unsupported verification scope')
    now=int(time.time() if now is None else now)
    return {**proof,'binding':proof_binding(manifest),'verificationScope':scope,'observedAt':now,'expiresAt':now+3600}


def current_proof(proof,manifest,now=None):
    now=time.time() if now is None else now
    return (proof.get('binding')==proof_binding(manifest)
            and proof.get('verificationScope') in ('registry-transport','native-harness','native-session')
            and type(proof.get('observedAt')) is int and type(proof.get('expiresAt')) is int
            and proof['observedAt']<=now<=proof['expiresAt']<=proof['observedAt']+3600)


def client_status(setup, proofs=()):
    setup=local_path(setup);m=json.loads((setup/'manifest.json').read_text())
    runtime_pins(m)
    if digest(m['executable'])!=m['executableSha256']:raise RegistryError('client changed; regenerate setup after review')
    doc=resolve([load(p) for p in m['configs']]);old=os.environ.get('CAPREG_CLIENT_VERSION')
    os.environ['CAPREG_CLIENT_VERSION']=m.get('clientVersion','')
    try:current=report(doc,m['ledger'],m['client'])
    finally:
        if old is None:os.environ.pop('CAPREG_CLIENT_VERSION',None)
        else:os.environ['CAPREG_CLIENT_VERSION']=old
    baseline=setup/'status.baseline.json'
    if not baseline.exists():
        with baseline.open('x') as stream:stream.write((setup/'status.json').read_text())
    initial={r['id']:r['entrySha256'] for r in json.loads(baseline.read_text())['entries']}
    by_id={row['id']:row for row in current['entries']}
    selected=list(proofs)
    if not selected:
        prior=json.loads((setup/'status.json').read_text())
        selected=sorted({e['path'] for row in prior.get('entries',[]) for e in row.get('evidence',[])})
    observations=[];ignored=0;unreadable=False
    for value in selected:
        try:
            path=local_path(value);proof=json.loads(path.read_text())
        except (RegistryError,OSError,ValueError,KeyError,TypeError):
            unreadable=True;ignored+=1;continue
        if not current_proof(proof,m):ignored+=1;continue
        observations.append((proof['observedAt'],str(path),proof))
    if unreadable:observations=[]  # An evidence error must not retain positives.
    for _,value,proof in sorted(observations,key=lambda row:row[0]):
        path=Path(value)
        if proof.get('verified') is not True:
            # A fresh failed/incomplete attempt supersedes earlier positives.
            for row in current['entries']:
                row['verified']=False;row['transportVerified']=False;row.pop('evidence',None)
                if row['status']=='verified':row['status']='ready'
            continue
        candidates=[]
        for row in proof.get('entries',[]):
            if row.get('verified'):candidates.append((row['id'],row.get('sha256'),row.get('evidence','native-client tool completion')))
        for call in proof.get('calls',[]):
            args=call.get('arguments',call.get('input',{}))
            if call.get('verified') and args.get('id'):candidates.append((args['id'],None,'native-client tool completion'))
        for ident,body_hash,kind in candidates:
            row=by_id.get(ident)
            if not row or row['status'] not in ('ready','verified') or initial.get(ident)!=row['entrySha256']:continue
            if body_hash:
                entry=doc['capabilities'][ident]
                if not entry.get('locator','').startswith('file:') or digest(entry['locator'][5:])!=body_hash:continue
            native=proof['verificationScope'] in ('native-harness','native-session')
            if native:row['verified']=True;row['status']='verified'
            else:row['transportVerified']=True
            row.setdefault('evidence',[]).append({'path':str(path),'kind':kind,'scope':proof['verificationScope'],
                                                'observedAt':proof['observedAt'],'expiresAt':proof['expiresAt']})
    for row in current['entries']:
        row['generated']=row['status'] in ('ready','verified')
        if row['status']=='ready':row['status']='generated'
    current['generatedCount']=sum(row['generated'] for row in current['entries'])
    current['verifiedCount']=sum(row['verified'] for row in current['entries'])
    current['blockedCount']=sum(row['status']=='blocked' for row in current['entries'])
    current['allGeneratedVerified']=current['generatedCount']>0 and current['generatedCount']==current['verifiedCount']
    current['proofsDoNotGrantTrust']=True
    current['ignoredHistoricalStaleOrUnboundProofs']=ignored
    current['qualificationState']='partial-native-evidence' if current['verifiedCount'] else 'unknown'
    atomic_json(setup/'status.json',current,digest(setup/'status.json'))
    return current
