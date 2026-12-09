"""Host-local recipe/handoff. Nothing from a registry layer is executed."""
import hashlib,json,os
from pathlib import Path
from .core import RegistryError,canonical
from .managed import local_path
from .operations import digest
FIXTURE=Path(__file__).with_name('fixture_http.py')

def plan(doc,ident,out):
    from .catalog import setup
    e=doc['capabilities'][ident];s=setup(e.get('setup',{}))
    result={'id':ident,'automatic':False,'entrySha256':hashlib.sha256(canonical(e).encode()).hexdigest(),
            'setup':s,'activationSeparate':True,'inferenceSettingsTouched':False}
    if s.get('recipe')=='synthetic-http-v1':
        result.update({'mode':'reviewed-fixture-copy','recipe':'synthetic-http-v1','sourceSha256':digest(FIXTURE)})
    else:result.update({'mode':'manual-vendor-handoff','instruction':'Use vendor instructions locally, review pinned artifacts, then bind and activate explicitly. Registry does not run installer commands.'})
    p=local_path(out)
    if p.exists():raise RegistryError('new installation plan path required')
    p.parent.mkdir(parents=True,exist_ok=True,mode=0o700);p.write_text(canonical(result));p.chmod(0o600)
    return result

def install_fixture(plan_path,expected,out):
    if digest(plan_path)!=expected:raise RegistryError('review exact installation plan hash')
    p=local_path(plan_path);d=json.loads(p.read_text())
    if d.get('recipe')!='synthetic-http-v1' or d.get('mode')!='reviewed-fixture-copy' or digest(FIXTURE)!=d.get('sourceSha256'):
        raise RegistryError('only the built-in pinned synthetic recipe can be installed here')
    target=local_path(out)
    if target.exists():raise RegistryError('new fixture installation directory required')
    target.mkdir(parents=True,mode=0o700)
    dest=target/'server.py';dest.write_bytes(FIXTURE.read_bytes());dest.chmod(0o600)
    return {'installed':True,'recipe':'synthetic-http-v1','artifact':str(dest),'artifactSha256':digest(dest),
            'started':False,'activated':False,'machineApprovalGranted':False}
