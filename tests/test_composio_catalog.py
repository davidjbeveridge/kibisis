"""Metadata-only Composio contract: never grant, execute or export identities."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

from capreg import composio_catalog as c
from capreg.core import RegistryError,canonical,resolve,validate
from capreg.managed import installed_files,readiness
from capreg.runtime import call_tool

PUBLIC={'reddit':{'toolkit':'reddit','toolCount':50,'catalogAvailable':True},
        'github':{'toolkit':'github','toolCount':10,'catalogAvailable':True}}
BINDING={'schemaVersion':1,'credentialKind':'project','projectRef':'fixture',
         'projectId':'private-project-sentinel','userId':'private-user-sentinel',
         'reviewedBy':'fixture owner','vaultRef':c.VAULT_REF}

def account(slug='reddit',status='ACTIVE',**extra):
    return {'id':'private-account-sentinel','user_id':BINDING['userId'],
            'project_id':BINDING['projectId'],'status':status,'toolkit':{'slug':slug},
            'credentials':{'access_token':'provider-secret-sentinel'},**extra}

def page(items,**extra):return json.dumps({'items':items,'next_cursor':None,**extra}).encode()

def metadata(accounts):
    def fetch(url,headers):
        assert headers['x-api-key']=='fixture-key-sentinel'
        parsed=urlsplit(url);params=parse_qs(parsed.query)
        if parsed.path.endswith('connected_accounts'):
            assert params['user_ids']==[BINDING['userId']]
            assert params['account_type']==['PRIVATE']
            assert 'statuses' not in params
            return page(accounts)
        assert parsed.path.endswith('toolkits')
        return page([{'slug':slug,'type':'native','raw':'provider-payload-sentinel'} for slug in PUBLIC])
    return c.ProjectMetadata(BINDING,'fixture-key-sentinel',fetch)

def document():
    doc=c.portable_layer(c.snapshot(PUBLIC,True))
    doc['profiles']={'test':{'harness':'opencode','expose':list(doc['capabilities']),'catalogAdapters':['composio']}}
    return resolve([doc])

class CatalogTests(unittest.TestCase):
    def test_official_table_count_and_slug_validation(self):
        text='Composio supports **2** toolkits\n| [Reddit](/toolkits/reddit.md) | `REDDIT` | 50 | 0 | OAUTH2 | yes |\n| [GitHub](/toolkits/github.md) | `GITHUB` | 10 | 0 | API_KEY | yes |\n'
        rows,complete=c.public_catalog(lambda url:text.encode())
        self.assertEqual(rows,PUBLIC);self.assertTrue(complete)
        self.assertFalse(c.public_catalog(lambda url:text.replace('**2**','**3**').encode())[1])
        self.assertFalse(c.public_catalog(lambda url:(text+text.splitlines()[1]+'\n').encode())[1])

    def test_project_scoped_complete_metadata_reduces_without_payload(self):
        states=metadata([account()]).reduce(PUBLIC)
        self.assertEqual(states['reddit']['linked'],'active');self.assertEqual(states['github']['linked'],'unlinked')
        state=c.snapshot(PUBLIC,True,states,context=c.scope_digest(BINDING,'r1'))
        safe=canonical(c.portable_layer(state))+canonical(c.local_view(state,BINDING,'r1',True))
        for sentinel in ('private-','provider-','fixture-key','scopeDigest','userId','projectId','headers','credentials'):
            self.assertNotIn(sentinel,safe)
        self.assertIn(c.VAULT_REF,safe)

    def test_revocation_disabled_ambiguous_and_pending(self):
        for value,want in [(account(status='REVOKED'),'revoked'),(account(is_disabled=True),'inactive'),
                           (account(auth_config={'is_disabled':True}),'inactive'),(account(status='EXPIRED'),'inactive'),
                           (account(status='INITIALIZING'),'unknown')]:
            self.assertEqual(metadata([value]).reduce(PUBLIC)['reddit']['linked'],want)
        self.assertEqual(metadata([account(),account(status='REVOKED')]).reduce(PUBLIC)['reddit']['linked'],'ambiguous')

    def test_wrong_identity_project_shared_or_unknown_status_block_whole_result(self):
        for extra,code in [({'user_id':'other'},'identity-scope-mismatch'),({'project_id':'other'},'project-scope-mismatch'),
                           ({'experimental':{'account_type':'SHARED'}},'shared-account-not-approved'),
                           ({'status':'NEW_UNKNOWN'},'unknown-account-status'),({'auth_config':[]},'partial-results')]:
            with self.subTest(code=code),self.assertRaises(c.DiscoveryBlocked) as ctx:metadata([account(**extra)]).reduce(PUBLIC)
            self.assertEqual(ctx.exception.code,code)

    def test_partial_pagination_never_produces_unlinked(self):
        for response in ({'items':[]},{'items':[],'next_cursor':None,'total_pages':2,'current_page':1},
                         {'items':[],'next_cursor':None,'total_items':1},{'items':[],'next_cursor':'same'}):
            adapter=c.ProjectMetadata(BINDING,'key',lambda *args:json.dumps(response).encode())
            with self.assertRaises(c.DiscoveryBlocked) as ctx:adapter.reduce(PUBLIC)
            self.assertEqual(ctx.exception.code,'partial-results')

    def test_provider_denial_is_not_reclassified_as_partial_or_unlinked(self):
        for code in ('unauthorized','insufficient-scope','transport-unavailable'):
            def fail(*args):raise c.DiscoveryBlocked(code)
            with self.assertRaises(c.DiscoveryBlocked) as ctx:c.ProjectMetadata(BINDING,'key',fail).reduce(PUBLIC)
            self.assertEqual(ctx.exception.code,code)

    def test_single_toolkit_filter_does_not_enumerate_other_user_accounts(self):
        calls=[]
        def fetch(url,headers):
            calls.append(url);parsed=urlsplit(url)
            if parsed.path.endswith('connected_accounts'):
                query=parse_qs(parsed.query)
                self.assertEqual(query['user_ids'],[BINDING['userId']]);self.assertEqual(query['toolkit_slugs'],['reddit'])
                self.assertEqual(query['account_type'],['PRIVATE']);return page([account()])
            return page([{'slug':s} for s in PUBLIC])
        states=c.ProjectMetadata(BINDING,'key',fetch).reduce(PUBLIC,'reddit')
        self.assertEqual(states,{'reddit':{'projectAvailable':True,'linked':'active'}});self.assertEqual(len(calls),2)

    def test_pagination_consumes_all_before_reduction(self):
        calls=[]
        def fetch(url,headers):
            calls.append(url)
            return page([{'slug':'reddit'}],next_cursor='second') if 'cursor=second' not in url else page([{'slug':'github'}],total_items=2)
        adapter=c.ProjectMetadata(BINDING,'key',fetch)
        self.assertEqual(len(adapter.pages('toolkits')),2);self.assertEqual(len(calls),2)

    def test_lock_binding_revision_stale_and_partial_erase_account_positives(self):
        state=c.snapshot(PUBLIC,True,metadata([account()]).reduce(PUBLIC),context=c.scope_digest(BINDING,'r1'),now=1000)
        self.assertEqual(c.local_view(state,BINDING,'r1',True,now=1001)[1]['linked'],'active')
        for binding,rev,auth,now in [(BINDING,'r1',False,1001),(BINDING,'r2',True,1001),
                                     ({**BINDING,'userId':'other'},'r1',True,1001),(BINDING,'r1',True,1901),
                                     (BINDING,'r1',True,999)]:
            self.assertTrue(all(r['linked']=='unknown' for r in c.local_view(state,binding,rev,auth,now)))
        state['accountsComplete']=False
        self.assertTrue(all(r['linked']=='unknown' for r in c.local_view(state,BINDING,'r1',True,1001)))
        self.assertTrue(all(not r['catalogAvailable'] for r in c.local_view(state,now=1901)))

    def test_tampered_sanitized_state_refused(self):
        for key,value in [('raw',{'credentials':'sentinel'}),('scopeDigest','private-user-sentinel')]:
            state=c.snapshot(PUBLIC,True);state[key]=value
            with self.assertRaises(c.DiscoveryBlocked):c.portable_layer(state)
        state=c.snapshot(PUBLIC,True);state['entries']['reddit']['accountId']='private-account-sentinel'
        with self.assertRaises(c.DiscoveryBlocked):c.local_view(state)

    def test_metadata_cannot_be_enabled_approved_or_dispatched(self):
        doc=document();ident='connector.composio.reddit';entry=doc['capabilities'][ident]
        self.assertEqual(call_tool(doc,'test','capability_search',{})['capabilities'],[])
        with self.assertRaises(RegistryError):installed_files(entry)
        self.assertIn('metadata',readiness(entry,{},'opencode'))
        with self.assertRaises(RegistryError):call_tool(doc,'test','upstream_call',{'id':ident,'tool':'anything'})
        for changes in ({'enabled':True},{'url':'https://example.com/mcp'},{'omissions':[]},
                        {'upstreamIdentity':'private-id'},{'tags':['private-id']}):
            changed=deepcopy(doc);changed['capabilities'][ident].update(changes)
            with self.assertRaises(RegistryError):validate(changed,True)

    def test_catalog_tool_optin_and_native_precedence(self):
        doc=document()
        out=call_tool(doc,'test','connector_catalog_search',{'query':'reddit'})
        row=out['connectors'][0];self.assertEqual(row['linked'],'unknown');self.assertFalse(row['executionAdvertised'])
        self.assertEqual(row['catalogRoute'],'connector.composio.reddit')
        native={'kind':'mcp','title':'Native Reddit','portability':'portable','provenance':{'source':'fixture','method':'review'},
                'connectorService':'reddit','url':'https://example.com/mcp'}
        doc['capabilities']['native.reddit']=native;doc['profiles']['test']['expose'].append('native.reddit')
        self.assertEqual(c.search(doc,'test','reddit')['connectors'][0]['preferredRoute'],'native.reddit')
        doc['capabilities']['native.other']=deepcopy(native);doc['profiles']['test']['expose'].append('native.other')
        row=c.search(doc,'test','reddit')['connectors'][0]
        self.assertTrue(row['selectionRequired']);self.assertIsNone(row['preferredRoute'])
        del doc['profiles']['test']['catalogAdapters']
        self.assertFalse(call_tool(doc,'test','runtime_policy',{})['composioCatalog'])
        with self.assertRaises(RegistryError):c.search(doc,'test')

    def test_stale_portable_catalog_never_advertises_available(self):
        doc=c.portable_layer(c.snapshot(PUBLIC,True,now=1000),now=1001)
        doc['profiles']={'test':{'harness':'opencode','expose':[],'catalogAdapters':['composio']}}
        self.assertFalse(c.search(doc,'test','reddit')['connectors'][0]['catalogAvailable'])

    def test_peer_projection_contains_only_public_fields_and_vault_ref(self):
        from capreg.peers import portable_layer
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'catalog.json';path.write_text(canonical(c.portable_layer(c.snapshot(PUBLIC,True))))
            projected,omissions=portable_layer(path)
            self.assertEqual(projected,json.loads(path.read_text()));self.assertEqual(omissions,[])

    def test_public_transport_rejects_headers_other_hosts_and_write_routes(self):
        for url,headers in [(c.PUBLIC,{'x-api-key':'sentinel'}),('https://evil.invalid',None),
                            (c.API+'/sessions',{}),(c.API+'/toolkits?session_id=sentinel',{})]:
            with self.assertRaises(c.DiscoveryBlocked):c.get_bytes(url,headers)

    def test_vault_locked_stops_before_item_and_raw_errors_suppressed(self):
        cfg={'mcp_servers':{'bitwarden':{'env':{'BW_CLI_PATH':'/fixture/bw','BW_SESSION':'session-secret-sentinel'}}}}
        with patch('pathlib.Path.read_text',return_value='fixture'),patch('tomllib.loads',return_value=cfg),patch('pathlib.Path.is_file',return_value=True),patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"status":"locked"}','raw-secret-sentinel')) as run:
            with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential()
        self.assertEqual(ctx.exception.code,'vault-locked');self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.args[0],['/fixture/bw','status']);self.assertNotIn('sentinel',str(ctx.exception))

    def test_vault_exact_item_hidden_field_and_no_key_in_argv(self):
        cfg={'mcp_servers':{'bitwarden':{'env':{'BW_CLI_PATH':'/fixture/bw','BW_SESSION':'session-secret-sentinel'}}}}
        item={'name':'Kibisis Composio API','revisionDate':'2026-11-22T12:00:00Z',
              'fields':[{'name':'COMPOSIO_API_KEY','type':1,'value':'key-secret-sentinel'}]}
        results=[subprocess.CompletedProcess([],0,'{"status":"unlocked"}',''),subprocess.CompletedProcess([],0,json.dumps(item),'')]
        with patch('pathlib.Path.read_text',return_value='fixture'),patch('tomllib.loads',return_value=cfg),patch('pathlib.Path.is_file',return_value=True),patch('subprocess.run',side_effect=results) as run:
            key,rev=c.vault_credential()
        self.assertEqual(key,'key-secret-sentinel');self.assertEqual(run.call_args.args[0],['/fixture/bw','get','item','Kibisis Composio API'])
        self.assertNotIn(key,canonical(run.call_args.args))

    def test_binding_requires_reviewed_local_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/'binding.json';path.write_text(canonical(BINDING))
            self.assertEqual(c.binding_config(path),BINDING)
            for extra in ({'credentialKind':'user'},{'projectRef':[]},{'apiKey':'sentinel'}):
                path.write_text(canonical({**BINDING,**extra}))
                with self.assertRaises(c.DiscoveryBlocked):c.binding_config(path)

    def test_protected_native_vault_binding_needs_no_codex_or_chatgpt(self):
        with patch.dict('os.environ',{'BW_CLI_PATH':'/fixture/bw','BW_SESSION':'session-secret-sentinel'},clear=True),patch('pathlib.Path.read_text',side_effect=AssertionError('must not read Codex config')),patch('pathlib.Path.is_file',return_value=True),patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"status":"locked"}','')):
            with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential()
            self.assertEqual(ctx.exception.code,'vault-locked')
        with patch.dict('os.environ',{'BW_SESSION':'partial-secret-sentinel'},clear=True),patch('subprocess.run') as run:
            with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential()
            self.assertEqual(ctx.exception.code,'vault-unavailable');run.assert_not_called()

    def test_explicit_protected_session_file_never_falls_back_after_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/'session';path.write_text('session-secret-sentinel');path.chmod(0o600)
            with patch.dict('os.environ',{'BW_CLI_PATH':'/fixture/bw'},clear=True),patch('pathlib.Path.is_file',return_value=True),patch('subprocess.run',return_value=subprocess.CompletedProcess([],0,'{"status":"locked"}','')) as run:
                with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential(path)
                self.assertEqual(ctx.exception.code,'vault-locked');self.assertEqual(run.call_count,1)
                self.assertEqual(run.call_args.kwargs['env']['BW_SESSION'],'session-secret-sentinel')
            path.chmod(0o644)
            with patch('subprocess.run') as run:
                with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential(path)
                self.assertEqual(ctx.exception.code,'protected-session-file-unavailable');run.assert_not_called()

    def test_targeted_vault_failure_categories_suppress_raw_messages(self):
        cfg={'mcp_servers':{'bitwarden':{'env':{'BW_CLI_PATH':'/fixture/bw','BW_SESSION':'session-sentinel'}}}}
        for message,code in [('Permission denied secret-sentinel','vault-item-lookup-denied'),('Not found secret-sentinel','vault-item-not-found'),('More than one result secret-sentinel','vault-item-ambiguous')]:
            results=[subprocess.CompletedProcess([],0,'{"status":"unlocked"}',''),subprocess.CompletedProcess([],1,'',message)]
            with patch.dict('os.environ',{},clear=True),patch('pathlib.Path.read_text',return_value='fixture'),patch('tomllib.loads',return_value=cfg),patch('pathlib.Path.is_file',return_value=True),patch('subprocess.run',side_effect=results) as run:
                with self.assertRaises(c.DiscoveryBlocked) as ctx:c.vault_credential()
                self.assertEqual(ctx.exception.code,code);self.assertNotIn('sentinel',str(ctx.exception));self.assertEqual(run.call_count,2)

    def test_agent_facing_states_are_separate_from_execution_grants(self):
        base={'toolkit':'reddit','catalogAvailable':True,'projectAvailable':True,'linked':'unlinked'}
        fixtures=[('supported-unlinked','unlinked',False,False),('linked-not-ready','active',False,False),
                  ('approved-unverified','active',True,False),('harness-verified','active',True,True),('unknown','unknown',True,True)]
        for stage,linked,approved,verified in fixtures:
            row=c.agent_view({**base,'linked':linked},approved=approved,verified=verified)
            self.assertEqual(row['agentState'],stage);self.assertFalse(row['executionAdvertised'])
            if linked=='unknown':self.assertFalse(row['approvedEnabled']);self.assertFalse(row['verifiedForHarness'])

    def test_check_detects_link_from_scoped_response_and_no_match_is_scope_limited(self):
        for accounts,want in [([account()],'linked-not-ready'),([],'supported-unlinked')]:
            with patch.object(c,'public_catalog',return_value=(PUBLIC,True)),patch.object(c,'binding_config',return_value=BINDING),patch.object(c,'vault_credential',return_value=('fixture-key-sentinel','r1')),patch.object(c,'ProjectMetadata',return_value=metadata(accounts)):
                result=c.check_toolkit('reddit','/fixture/mapping.json')
            self.assertTrue(result['accountsObserved']);self.assertEqual(result['connector']['agentState'],want)
            self.assertFalse(result['consumerContextVerified']);self.assertEqual(result['upstreamCalls'],0)
            self.assertNotIn('private-',canonical(result));self.assertNotIn('sentinel',canonical(result))
            if not accounts:self.assertEqual(result['connector']['accountObservation'],'no-matching-account-in-reviewed-project-user')

    def test_check_missing_mapping_or_denial_never_seeds_reported_link(self):
        for category in ('binding-unavailable','insufficient-scope','unauthorized','vault-item-lookup-denied'):
            with patch.object(c,'public_catalog',return_value=(PUBLIC,True)),patch.object(c,'binding_config',side_effect=c.DiscoveryBlocked(category)),patch.object(c,'vault_credential') as vault:
                result=c.check_toolkit('reddit')
            self.assertEqual(result['blocker'],category);self.assertEqual(result['connector']['linked'],'unknown')
            self.assertFalse(result['accountsObserved']);vault.assert_not_called()

    def test_agent_catalog_uses_only_current_protected_local_observations(self):
        doc=document()
        for linked,stage in [('active','linked-not-ready'),('unlinked','supported-unlinked'),('unknown','unknown')]:
            with patch.object(c,'runtime_observations',return_value=([{'toolkit':'reddit','linked':linked}],None)):
                row=call_tool(doc,'test','connector_catalog_search',{'query':'reddit'})['connectors'][0]
            self.assertEqual(row['agentState'],stage);self.assertFalse(row['executionAdvertised'])
            self.assertFalse(row['approvedEnabled']);self.assertFalse(row['verifiedForHarness'])
        with patch.dict('os.environ',{'CAPREG_COMPOSIO_STATE':'/fixture/state','CAPREG_COMPOSIO_BINDING':'/fixture/binding','CAPREG_COMPOSIO_SESSION_FILE':'/fixture/session'}),patch.object(c,'status',return_value={'connectors':[{'toolkit':'reddit','linked':'unknown'}],'blocker':'vault-locked'}) as status:
            rows,blocker=c.runtime_observations();self.assertEqual(blocker,'vault-locked');self.assertEqual(rows[0]['linked'],'unknown')
            status.assert_called_once_with('/fixture/state','/fixture/binding','/fixture/session')

    def test_consumer_key_never_sent_to_platform_account_api(self):
        with patch.object(c,'get_bytes') as fetch:
            with self.assertRaises(c.DiscoveryBlocked) as ctx:c.ProjectMetadata(BINDING,'ck_fixture_not_a_real_key',fetch)
            self.assertEqual(ctx.exception.code,'consumer-credential-not-platform-project');fetch.assert_not_called()
        with patch.object(c,'vault_credential',side_effect=c.DiscoveryBlocked('vault-field-missing')):
            out=c.vault_check('/fixture/session')
        self.assertEqual(out['blocker'],'vault-field-missing');self.assertEqual(out['providerRequests'],0)

    def test_local_public_rows_need_no_global_catalog_merge_and_are_bounded(self):
        doc={'schemaVersion':1,'layer':'global','capabilities':{},'profiles':{'p':{'harness':'opencode','expose':[],'catalogAdapters':['composio']}}}
        rows=[{'toolkit':'fixture_'+str(i),'catalogAvailable':True,'linked':'unknown'} for i in range(150)]
        result=c.search(doc,'p',local_rows=rows)
        self.assertEqual(len(result['connectors']),100);self.assertEqual(result['matchesCount'],150);self.assertTrue(result['truncated'])
        self.assertTrue(all(not r['executionAdvertised'] for r in result['connectors']));self.assertEqual(doc['capabilities'],{})
        missing=c.search(doc,'p','reddit',[],observation_blocker='invalid-sanitized-state')
        self.assertEqual(missing['accountDiscoveryState'],'unknown');self.assertEqual(missing['observationBlocker'],'invalid-sanitized-state')

    def test_refresh_does_not_retain_account_positives_on_forbidden_or_lock(self):
        from capreg.operations import digest
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve();state=path/'state.json';binding=path/'binding.json';binding.write_text(canonical(BINDING))
            state.write_text(canonical(c.snapshot(PUBLIC,True,metadata([account()]).reduce(PUBLIC),context=c.scope_digest(BINDING,'r1'))))
            for index,code in enumerate(('vault-locked','insufficient-scope','unauthorized')):
                with patch.object(c,'public_catalog',return_value=(PUBLIC,True)),patch.object(c,'vault_credential',side_effect=c.DiscoveryBlocked(code)):
                    out=c.refresh(state,path/f'preview{index}.json',binding,True,digest(state))
                self.assertEqual(out['blocker'],code);self.assertFalse(out['accountsComplete'])
                self.assertTrue(all(r['linked']=='unknown' for r in c.status(state)['connectors']))
                self.assertNotIn('private-',(path/f'preview{index}.json').read_text())

    def test_partial_public_refresh_marks_old_catalog_unavailable(self):
        from capreg.operations import digest
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve();state=path/'state.json';state.write_text(canonical(c.snapshot(PUBLIC,True)))
            with patch.object(c,'public_catalog',side_effect=c.DiscoveryBlocked('transport-unavailable')):
                out=c.refresh(state,path/'preview.json',expected=digest(state))
            self.assertFalse(out['catalogComplete'])
            self.assertTrue(all(not e['catalog']['available'] for e in json.loads((path/'preview.json').read_text())['capabilities'].values()))
            with self.assertRaises(RegistryError):c.refresh(state,path/'another.json')

    def test_installed_sdk_metadata_advertisement_is_optin(self):
        sdk=Path.home()/'.paperclip/cli/installs/npm/2026.1005.0/node_modules/@modelcontextprotocol/sdk'
        if not sdk.is_dir():self.skipTest('existing MCP SDK unavailable')
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            for optin in (True,False):
                doc=document()
                # Public substring search also matches Reddit Ads; select the named route.
                doc['capabilities']['connector.composio.reddit_ads']=c.catalog_entry('reddit_ads',True,1,int(time.time())+900)
                if not optin:del doc['profiles']['test']['catalogAdapters']
                registry=Path(tmp)/'catalog.json';registry.write_text(canonical(doc))
                result=subprocess.run(['node',str(root/'examples/catalog_sdk_client.mjs'),str(sdk),sys.executable,str(root),str(registry),'test',str(optin).lower()],capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,0,'isolated metadata MCP proof failed; diagnostics suppressed')
                proof=json.loads(result.stdout);self.assertEqual(proof['catalogToolAdvertised'],optin)
                self.assertEqual(proof['upstreamCalls'],0);self.assertEqual(proof['runnableRedditEntries'],0)

if __name__=='__main__':unittest.main()
