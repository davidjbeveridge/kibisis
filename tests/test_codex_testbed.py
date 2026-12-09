import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import tomllib
SPEC=importlib.util.spec_from_file_location('testbed',Path(__file__).resolve().parents[1]/'examples/prepare_codex_testbed.py')
MOD=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(MOD)
class TestbedTests(unittest.TestCase):
    def test_isolation_and_no_auth_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);native=p/'native';native.mkdir();(native/'config.toml').write_text('model="original"\n');(native/'auth.json').write_text('DO-NOT-COPY')
            with patch.object(MOD,'server_entry',return_value={'command':'fixture','args':[]}):
                out=MOD.prepare(p/'testbeds',native/'config.toml','fixture','fixture','fixture','fixture')
            home=Path(out['home']);d=tomllib.loads((home/'config.toml').read_text())
            self.assertNotIn('model',d);self.assertEqual(list(d['mcp_servers']),['capability_registry'])
            self.assertFalse((home/'auth.json').exists());self.assertFalse((home/'sessions').exists());self.assertEqual((native/'config.toml').read_text(),'model="original"\n')
            self.assertEqual(home.stat().st_mode & 0o777,0o700)
            self.assertEqual((home/'config.toml').stat().st_mode & 0o777,0o600)
    def test_symlink_parent_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'target').mkdir();(p/'link').symlink_to(p/'target')
            with self.assertRaises(ValueError):MOD.prepare(p/'link','missing','a','b','c','d')

    def test_unsafe_destinations_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);native=p/'native';native.mkdir();(native/'config.toml').write_text('')
            repo=p/'repo';repo.mkdir();(repo/'.git').mkdir()
            for dest in [Path('relative'),native,native/'child',repo,repo/'child']:
                with self.assertRaises(ValueError):MOD.prepare(dest,native/'config.toml','a','b','c','d')
    def test_exact_result_not_substring(self):
        spec=importlib.util.spec_from_file_location('proof',Path(__file__).resolve().parents[1]/'examples/verify_codex_testbed.py');proof=importlib.util.module_from_spec(spec);spec.loader.exec_module(proof)
        self.assertTrue(proof.matching_output({'structuredContent':{'executed':True,'exitCode':0,'stdout':'abc\n'}},'abc'))
        for v in [{'executed':True,'exitCode':1,'stdout':'abc'},{'executed':False,'exitCode':0,'stdout':'abc'},{'executed':True,'exitCode':0,'stdout':'contains abc'}]:
            self.assertFalse(proof.matching_output({'structuredContent':v},'abc'))
        self.assertFalse(proof.matching_output({'isError':True,'structuredContent':{'executed':True,'exitCode':0,'stdout':'abc'}},'abc'))
