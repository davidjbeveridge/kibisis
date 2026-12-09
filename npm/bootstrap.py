"""Install from the exact npm package payload, not a pip/PyPI lookup."""
from pathlib import Path
import sys
import subprocess
sys.dont_write_bytecode = True
source = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(source))
from capreg.kib_install import install
from capreg.core import canonical
try:
    result = install(source)
    print(canonical(result),end='')
    print('Kibisis installed. Run '+result['launcher']+' setup to review native integrations; add ~/.local/bin to PATH if needed.')
    if sys.argv[1:2] == ['--setup']:
        raise SystemExit(subprocess.call([result['launcher'],'setup',*sys.argv[2:]]))
except (OSError, ValueError, KeyError, TypeError) as exc:
    print('Kibisis install blocked; check Python, private state, and existing launcher ownership.',file=sys.stderr)
    raise SystemExit(2)
