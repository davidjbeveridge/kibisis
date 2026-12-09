"""Retain a complete disposable catalog/proposal/install/activation/peer proof."""
import argparse,hashlib,json,os,pathlib,selectors,shutil,signal,subprocess,sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from capreg.core import canonical,load,resolve
from capreg.managed import local_path,fingerprint
from capreg.local_http import contract_hash
from capreg.operations import digest
def run(out,sdk):
    out=local_path(out)
    if out.exists():raise ValueError('Choose a new qualification directory')
    out.mkdir(parents=True,mode=0o700)
    env={k:os.environ[k] for k in ('PATH','HOME','LANG','LC_ALL','TMPDIR') if k in os.environ};env['PYTHONDONTWRITEBYTECODE']='1'
    def cli(configs,*args):
        r=subprocess.run([sys.executable,'-m','capreg',*[x for p in configs for x in ('--config',str(p))],*map(str,args)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=40)
        if r.returncode:raise RuntimeError('Qualification CLI blocked; raw diagnostics suppressed')
        return json.loads(r.stdout)
    proof={'version':'0.13.0','verified':False,'modelPrompts':0,'productionEdits':False,'liveWatcherStarted':False,'rawLogsExported':False}
    fixture=None
    try:
        peer=out/'peer-a';other=out/'peer-b';bundle=out/'synthetic.bundle'
        cli([],'peer-init','--repo',peer,'--peer','FixtureA')
        cli([],'peer-put','--repo',peer,'--label','global','--source',ROOT/'examples/managed_catalog.global.json')
        cli([],'peer-export','--repo',peer,'--out',bundle)
        cli([],'peer-seed','--repo',other,'--bundle',bundle,'--peer','FixtureB')
        shared=peer/'layers/global.json';ident='mcp.synthetic-editor'
        install=out/'install-plan.json';cli([shared],'install-plan','--id',ident,'--out',install)
        installed=cli([],'install-fixture','--plan',install,'--expected-sha256',digest(install),'--out',out/'installed')
        fixture=subprocess.Popen([sys.executable,installed['artifact'],'--port','0'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
        selector=selectors.DefaultSelector();selector.register(fixture.stdout,selectors.EVENT_READ)
        if not selector.select(4):raise RuntimeError('Fixture startup timeout')
        url=fixture.stdout.readline().strip();selector.close()
        binding=out/'machine-binding.json'
        cli([shared],'local-bind','--id',ident,'--url',url,'--expected-sha256',fingerprint(load(shared)['capabilities'][ident]),'--out',binding)
        configs=[shared,binding];doc=resolve([load(p) for p in configs]);contract=ROOT/'examples/local_http_contract.json'
        entries={}
        for harness in ('paperclip','opencode','codex'):
            state=out/(harness+'.machine.json');cli([],'machine-init','--state',state)
            request=out/(harness+'.request.json');receipt=out/(harness+'.sdk-proof.json')
            request.write_text(canonical({'configs':[str(p) for p in configs],'profile':'catalog-'+harness,'state':str(state),'queue':str(out/(harness+'.queue')),
                'id':ident,'harness':harness,'url':url,'contract':str(contract),'contractSha256':contract_hash(json.loads(contract.read_text())),
                'entrySha256':fingerprint(doc['capabilities'][ident]),'artifact':installed['artifact']}))
            r=subprocess.run([shutil.which('node'),str(ROOT/'examples/verify_registry_management.mjs'),str(sdk),sys.executable,str(ROOT),str(request),str(receipt)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=60)
            if r.returncode:raise RuntimeError('SDK qualification blocked; raw diagnostics suppressed')
            entries[harness]=json.loads(receipt.read_text())
        state=out/'peer-b.machine.json';cli([],'machine-init','--state',state)
        request=out/'peer-b.request.json';receipt=out/'peer-b.sdk-proof.json'
        request.write_text(canonical({'configs':[str(other/'layers/global.json')],'profile':'catalog-paperclip','state':str(state),'id':ident,'mode':'peer'}))
        r=subprocess.run([shutil.which('node'),str(ROOT/'examples/verify_registry_management.mjs'),str(sdk),sys.executable,str(ROOT),str(request),str(receipt)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=40)
        if r.returncode:raise RuntimeError('Inactive peer qualification blocked')
        proof['peer']=json.loads(receipt.read_text());proof['gateways']=entries
        # Take one agent-staged proposal through the actual review/apply/rollback CLI.
        q=out/'paperclip.queue';p=next(q.glob('*.json'));proposal=json.loads(p.read_text());review=out/'review.json'
        before=shared.read_bytes()
        cli(configs,'proposal-review','--queue',q,'--proposal',p.stem,'--expected-sha256',digest(p),'--target',shared,'--owner','Fixture operator','--out',review)
        applied=cli([],'reconcile-apply','--plan',review,'--expected-sha256',digest(review))
        cli(configs,'reconcile-rollback','--target',shared,'--backup',applied['backup'],'--expected-sha256',digest(shared))
        proof['proposalReviewedAppliedRolledBack']=shared.read_bytes()==before
        proof['allLocalActivationsRevoked']=all(not json.loads((out/(h+'.machine.json')).read_text())['approvals'][ident]['enabled'] for h in entries)
        proof['sharedMetadataHasNoLocalEndpoint']='127.0.0.1' not in shared.read_text()
        proof['verified']=all(p['verified'] for p in entries.values()) and proof['peer']['verified'] and proof['proposalReviewedAppliedRolledBack'] and proof['allLocalActivationsRevoked']
    except Exception as e:proof['blockerType']=type(e).__name__
    finally:
        if fixture:
            if fixture.poll() is None:
                os.killpg(fixture.pid,signal.SIGTERM)
                try:fixture.communicate(timeout=5)
                except subprocess.TimeoutExpired:os.killpg(fixture.pid,signal.SIGKILL);fixture.communicate()
            proof['fixtureStopped']=fixture.poll() is not None
        proof['sourceCommit']=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
        proof['sourceWorkingTreeClean']=not subprocess.check_output(['git','status','--porcelain'],cwd=ROOT,text=True).strip()
        (out/'proof.json').write_text(canonical(proof))
    return proof
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',required=True);p.add_argument('--sdk',required=True);a=p.parse_args()
    result=run(a.out,a.sdk);print(canonical(result));raise SystemExit(0 if result['verified'] else 2)
