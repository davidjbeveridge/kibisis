import io,json,pathlib,tarfile,tempfile,unittest
from unittest.mock import patch
from examples.native_management_probe import wait_connected
from examples.stage_pi import stage
class NativeProbeTests(unittest.TestCase):
    def test_initial_empty_and_failed_snapshots_do_not_count_as_connection(self):
        replies=[{'data':[]},{'data':[{'name':'capability_registry','status':{'status':'failed'}}]},{'data':[{'name':'capability_registry','status':{'status':'connected'}}]}]
        with patch('examples.native_management_probe.time.sleep'):
            result=wait_connected(lambda route:replies.pop(0),'capability_registry')
        self.assertTrue(result['initialSnapshotEmpty']);self.assertEqual(result['observations'],3)
    def test_missing_native_connection_is_bounded(self):
        with patch('examples.native_management_probe.time.monotonic',side_effect=[0,0,11]),patch('examples.native_management_probe.time.sleep'):
            with self.assertRaises(RuntimeError):wait_connected(lambda route:{'data':[]},'capability_registry')
    def test_pi_facade_is_direct_and_other_harnesses_keep_their_native_shape(self):
        from capreg.interop import native_entry
        entry={'command':'/usr/bin/node','args':['fixture.js']}
        self.assertEqual(native_entry('pi',entry)['exposure'],'direct')
        self.assertNotIn('exposure',native_entry('claude',entry))
        self.assertEqual(entry,{'command':'/usr/bin/node','args':['fixture.js']})
    def test_pi_checksum_failure_creates_no_runtime(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t).resolve();archive=root/'bad.tgz';archive.write_bytes(b'not a release')
            with patch('examples.stage_pi.platform.system',return_value='Darwin'),patch('examples.stage_pi.platform.machine',return_value='arm64'):
                with self.assertRaises(ValueError):stage(root/'runtime',archive)
            self.assertFalse((root/'runtime').exists())

class NativeCallEvidenceTests(unittest.TestCase):
    def test_pi_end_without_observed_matching_arguments_is_not_exact_call_proof(self):
        from examples.qualify_native_calls import native_calls
        args={'id':'mcp.synthetic-editor','tool':'fixture_read','arguments':{}}
        end={'type':'tool_execution_end','toolCallId':'c','toolName':'mcp__capability_registry__upstream_call','result':{'content':[{'text':'CAPREG_LOCAL_FIXTURE_OK'}],'isError':False}}
        self.assertFalse(native_calls([end],args)[0]['inputMatches'])
        start={'type':'tool_execution_start','toolCallId':'c','args':args}
        self.assertTrue(native_calls([start,end],args)[0]['inputMatches'])
        start['args']={'id':'wrong'}
        self.assertFalse(native_calls([start,end],args)[0]['inputMatches'])
    def test_native_error_marker_is_preserved_for_revocation_evidence(self):
        from examples.qualify_native_calls import native_calls
        event={'type':'tool_use','part':{'tool':'capability_registry_upstream_call','state':{'input':{},'status':'error','error':'synthetic blocked'}}}
        row=native_calls([event],{})[0];self.assertTrue(row['error']);self.assertFalse(row['marker'])
