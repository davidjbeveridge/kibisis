"""Create an isolated, unauthenticated native Codex testbed. Never read auth stores."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from capreg.codexinstall import server_entry,toml_value


def prepare(parent, native, registry, sdk, node, python, model=None):
    if model is not None:raise ValueError('Configure inference separately in the testbed harness; --model is retired')
    parent=Path(parent).expanduser()
    if not parent.is_absolute():raise ValueError('Testbed parent must be absolute')
    if parent.is_symlink():raise ValueError('Testbed parent must not be a symlink')
    parent=parent.resolve()
    native_home=Path(native).expanduser().resolve().parent
    if parent==native_home or native_home in parent.parents:raise ValueError('Testbed must not be inside native Codex home')
    if any((p/'.git').exists() for p in (parent,*parent.parents)):raise ValueError('Testbed must stay outside Git worktrees')
    parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    before=Path(native).read_bytes()
    entry=server_entry([Path(registry)],'codex-registry',Path(sdk),str(node),str(python))
    home=Path(tempfile.mkdtemp(prefix='codex-testbed-',dir=parent))
    work=home/'workspace';work.mkdir(mode=0o700)
    config='approval_policy = "never"\nsandbox_mode = "read-only"\ncli_auth_credentials_store = "file"\n[features]\napps = false\nplugins = false\nmemories = false\ncode_mode = true\ncode_mode_only = true\ncode_mode_tool_search = true\n[mcp_servers.capability_registry]\n'
    config+=''.join(k+' = '+toml_value(v)+'\n' for k,v in entry.items())
    tomllib.loads(config)
    (home/'config.toml').write_text(config);(home/'config.toml').chmod(0o600)
    if Path(native).read_bytes()!=before:raise RuntimeError('Native config changed concurrently')
    receipt={'home':str(home),'workspace':str(work),'nativeConfigSha256':hashlib.sha256(before).hexdigest(),'nativeConfigUnchanged':True,'authenticationCopied':False,'sessionsCopied':False,'status':'prepared; separate native login required'}
    (home/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    return receipt

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--parent',default=str(Path.home()/'.local/share/capability-registry/testbeds'))
    p.add_argument('--native',default=str(Path.home()/'.codex/config.toml'))
    p.add_argument('--registry',default=str(Path.home()/'.local/share/capability-registry/codex-registry.json'))
    p.add_argument('--sdk',required=True);p.add_argument('--node',required=True);p.add_argument('--python',required=True);p.add_argument('--model',help='Retired: configure inference separately')
    print(json.dumps(prepare(**vars(p.parse_args())),indent=2))
