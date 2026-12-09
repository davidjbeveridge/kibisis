import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from capreg.nativecopy import native_readiness

class ReadinessTests(unittest.TestCase):
    def test_reports_local_paths_and_refs_without_values_or_execution(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'config.toml';p.write_text('''[mcp_servers.local]
command="/usr/bin/true"
args=["/missing/entrypoint.py"]
env_vars=["CAPREG_TEST_REFERENCE"]
[mcp_servers.local.env]
SECRET="secret-sentinel"
[mcp_servers.remote]
url="https://example.invalid/mcp"
bearer_token_env_var="CAPREG_TEST_REFERENCE"
http_headers={Authorization="secret-sentinel"}
[mcp_servers.disabled]
command="/missing/launcher"
enabled=false
''')
            with patch.dict('os.environ',{'CAPREG_TEST_REFERENCE':'secret-sentinel'}),patch('subprocess.run',side_effect=AssertionError('must not execute')):
                out=native_readiness(p)
            self.assertNotIn('secret-sentinel',json.dumps(out));self.assertFalse(out['networkRequests']);self.assertTrue(out['sourceUnchanged']);rows={r['server']:r for r in out['servers']}
            self.assertTrue(rows['local']['launcherAvailable']);self.assertEqual(rows['local']['missingExplicitLocalEntrypoints'],1);self.assertEqual(rows['remote']['referencesPresentInInspectorEnvironment'],1);self.assertEqual(rows['disabled']['readiness'],'disabled natively; remains disabled')
