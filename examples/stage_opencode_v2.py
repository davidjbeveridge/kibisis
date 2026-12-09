"""Stage a pinned official npm platform binary, without npm/postinstall or PATH edits.

Verifies npm registry ECDSA signatures and SHA512 integrity. SLSA provenance is
inspected for the official build repository; this is not a Sigstore verifier.
"""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import platform
import re
import subprocess
import tarfile
import tempfile
import urllib.request


def fetch(url):
    if not url.startswith('https://registry.npmjs.org/'):
        raise ValueError('Only official npm registry artifacts are allowed')
    with urllib.request.urlopen(url,timeout=90) as response:return response.read()


def metadata(name, version):
    value=json.loads(fetch('https://registry.npmjs.org/'+name.replace('/','%2f')+'/'+version))
    if value['name']!=name or value['version']!=version:raise ValueError('Release identity mismatch')
    return value


def verify_signature(meta, keys):
    message=(meta['name']+'@'+meta['version']+':'+meta['dist']['integrity']).encode()
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);(root/'message').write_bytes(message)
        for signature in meta['dist']['signatures']:
            key=next((k for k in keys if k['keyid']==signature['keyid']),None)
            if not key:continue
            der=base64.b64decode(key['key'])
            (root/'public.der').write_bytes(der);(root/'signature').write_bytes(base64.b64decode(signature['sig']))
            subprocess.run(['openssl','pkey','-pubin','-inform','DER','-in',str(root/'public.der'),'-out',str(root/'public.pem')],check=True,capture_output=True)
            ssh=subprocess.check_output(['ssh-keygen','-i','-m','PKCS8','-f',str(root/'public.pem')],text=True).split()
            keyid='SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(ssh[1])).digest()).decode().rstrip('=')
            if keyid!=key['keyid']:raise ValueError('Registry SSH key fingerprint mismatch')
            result=subprocess.run(['openssl','dgst','-sha256','-verify',str(root/'public.pem'),'-signature',str(root/'signature'),str(root/'message')],capture_output=True)
            if result.returncode==0:return keyid
    raise ValueError('No valid npm registry signature')


def provenance(meta):
    value=json.loads(fetch(meta['dist']['attestations']['url']))
    expected=base64.b64decode(meta['dist']['integrity'].split('-',1)[1]).hex()
    for attestation in value['attestations']:
        envelope=attestation.get('bundle',{}).get('dsseEnvelope',{})
        if not envelope.get('payload'):continue
        statement=json.loads(base64.b64decode(envelope['payload']))
        if statement.get('predicateType')!='https://slsa.dev/provenance/v1':continue
        definition=statement['predicate']['buildDefinition']
        workflow=definition['externalParameters']['workflow']
        if workflow['repository']!='https://github.com/anomalyco/opencode':raise ValueError('Unexpected publisher source')
        if not any(s.get('digest',{}).get('sha512')==expected for s in statement['subject']):raise ValueError('Attestation digest mismatch')
        return {'repository':workflow['repository'],'workflow':workflow['path'],'resolvedDependencies':definition['resolvedDependencies'],
                'verification':'payload inspected and digest bound; Sigstore bundle not cryptographically verified'}
    raise ValueError('Official build provenance unavailable')


def stage(version,out):
    if not re.fullmatch(r'2\.\d+\.\d+',version):raise ValueError('Explicit stable V2 version required')
    if platform.system()!='Darwin' or platform.machine()!='arm64':raise ValueError('This reviewed stager targets macOS arm64')
    out=Path(out).expanduser()
    if not out.is_absolute() or out.exists():raise ValueError('New absolute staging directory required')
    for p in (out,*out.parents):
        if p.is_symlink() or (p/'.git').exists():raise ValueError('Stage outside Git using nonsymlink paths')
        if p in (Path.home()/'.codex',Path.home()/'.config/opencode',Path.home()/'.paperclip'):
            raise ValueError('Stage outside active client homes')
    main=metadata('@opencode/cli',version);binary=metadata('@opencode/cli-darwin-arm64',version)
    if main['optionalDependencies']['@opencode/cli-darwin-arm64']!=version:raise ValueError('Platform package version mismatch')
    keys=json.loads(fetch('https://registry.npmjs.org/-/npm/v1/keys'))['keys']
    signatures={m['name']:verify_signature(m,keys) for m in (main,binary)}
    sources={m['name']:provenance(m) for m in (main,binary)}
    data=fetch(binary['dist']['tarball'])
    if 'sha512-'+base64.b64encode(hashlib.sha512(data).digest()).decode()!=binary['dist']['integrity']:raise ValueError('Artifact integrity mismatch')
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as archive:
        candidates=[m for m in archive.getmembers() if m.isfile() and m.name in ('package/bin/opencode','package/bin/opencode.exe','package/opencode','package/opencode.exe')]
        if len(candidates)!=1:raise ValueError('Unexpected platform binary layout')
        member=candidates[0]
        if member.size>400_000_000:raise ValueError('Unexpected executable size')
        payload=archive.extractfile(member).read()
    out.mkdir(parents=True,mode=0o700);file=out/'opencode';file.write_bytes(payload);file.chmod(0o700)
    receipt={'version':version,'platform':'darwin-arm64','executable':str(file),'sha256':hashlib.sha256(payload).hexdigest(),
             'packageIntegrity':binary['dist']['integrity'],'tarball':binary['dist']['tarball'],'registrySignatureKeys':signatures,
             'provenance':sources,'installScriptsExecuted':False,'pathEdited':False}
    (out/'release.json').write_text(json.dumps(receipt,indent=2)+'\n');return receipt


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',required=True);p.add_argument('--out',required=True);a=p.parse_args()
    print(json.dumps(stage(a.version,a.out),indent=2))
