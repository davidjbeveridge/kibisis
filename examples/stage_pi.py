"""Stage the reviewed official Pi 1.6.0 macOS arm64 archive; no install scripts."""
import argparse,hashlib,io,json,platform,tarfile,urllib.request
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from capreg.managed import local_path
VERSION='1.6.0'
SHA256='6429287b7ae98d726ec577815d14fd680e7c587e89ecc5153b4a145dc4adba33'
URL='https://github.com/earendil-works/pi/releases/download/v1.6.0/pi-darwin-arm64.tar.gz'
def stage(out,archive=None):
    if platform.system()!='Darwin' or platform.machine()!='arm64':raise ValueError('reviewed macOS arm64 release only')
    target=local_path(out)
    if target.exists():raise ValueError('new isolated runtime directory required')
    if archive:data=Path(archive).read_bytes()
    else:
        with urllib.request.urlopen(URL,timeout=30) as r:data=r.read(70000000)
    if hashlib.sha256(data).hexdigest()!=SHA256:raise ValueError('official pinned artifact checksum mismatch')
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as t:
        members=t.getmembers()
        if len(members)>1000 or sum(m.size for m in members)>250000000:raise ValueError('bounded release required')
        for m in members:
            p=Path(m.name)
            if not p.parts or p.parts[0]!='pi' or '..' in p.parts or p.is_absolute() or not (m.isdir() or m.isfile()):raise ValueError('unsafe archive member')
        if sum(m.name=='pi/pi' and m.isfile() for m in members)!=1:raise ValueError('expected native executable missing')
        target.mkdir(parents=True,mode=0o700)
        for m in members:
            dest=target/m.name
            if m.isdir():dest.mkdir(parents=True,exist_ok=True,mode=0o700)
            else:
                dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                with dest.open('xb') as f:f.write(t.extractfile(m).read())
                dest.chmod(0o700 if m.name=='pi/pi' else 0o600)
    receipt={'version':VERSION,'archiveSha256':SHA256,'source':URL,'executable':str(target/'pi/pi'),
             'executableSha256':hashlib.sha256((target/'pi/pi').read_bytes()).hexdigest(),
             'verification':'pinned official release asset digest; not a code-signature or Sigstore attestation',
             'installScriptsExecuted':False,'pathEdited':False}
    (target/'release.json').write_text(json.dumps(receipt,indent=2)+'\n');return receipt
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',required=True);p.add_argument('--archive');a=p.parse_args();print(json.dumps(stage(a.out,a.archive),indent=2))
