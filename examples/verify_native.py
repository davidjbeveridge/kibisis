"""Explicit native Codex check. Persist only allowlisted proof, never client logs."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def snapshot(path):
    if not path.exists():
        return None
    stat=path.stat()
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--sdk-root',required=True)
    parser.add_argument('--config',default='local/local-tools.json')
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--out',help='Optional new JSON proof file; never overwritten')
    args=parser.parse_args()
    watched=[Path.home()/'.codex/config.toml',Path.home()/'.paperclip/instances/default/harness/codex-subscription']
    before=[snapshot(path) for path in watched]
    command=[sys.executable,'-m','capreg','--config',args.config,'codex-probe','--profile','codex-local-tools',
             '--sdk-root',args.sdk_root,'--id','cli.node']
    if args.execute:
        command.append('--execute')
    result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=200)
    if result.returncode:
        print('Native verification blocked; raw diagnostics suppressed.',file=sys.stderr)
        return 2
    proof=json.loads(result.stdout)
    proof['configFileStatsUnchanged']=[snapshot(path) for path in watched]==before
    if args.out:
        with Path(args.out).open('x') as out:
            json.dump(proof,out,sort_keys=True,indent=2);out.write('\n')
    print(json.dumps(proof,sort_keys=True,indent=2))
    return 0 if not args.execute or proof.get('verified') and proof['configFileStatsUnchanged'] else 2

if __name__=='__main__':raise SystemExit(main())
