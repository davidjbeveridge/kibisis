"""Synthetic-only Hermes YAML interop qualification; never touches a live home."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg import catalog, interop, managed, watch
from capreg.core import RegistryError, canonical, validate
from capreg.hermes_yaml import add_server, parse_servers
from capreg.importers import import_config
from capreg.operations import digest
from scripts import release
from tests.test_catalog_workflow import document


ENTRY = {'command': '/node', 'args': ['server', '--read-only'],
         'env': {'CAPREG_READ_ONLY_CEILING': '1'}}
SECRET = 'HERMES_SYNTHETIC_SECRET_NEVER_PERSIST'


def real_yaml():
    return ('# Hermes operator settings remain opaque\n'
            'model: "OPERATOR_MODEL_SENTINEL"\n'
            'provider:\n'
            '  owned:\n'
            '    token: "PROVIDER_TOKEN_SENTINEL"\n'
            'mcp_servers:\n'
            '  local:\n'
            '    command: \'/synthetic/local-command\'\n'
            '    args:\n'
            '    - "--config"\n'
            '    - "LOCAL_ARG_SENTINEL"\n'
            '    env:\n'
            '      LOCAL_ENV: "LOCAL_ENV_SENTINEL"\n'
            '    empty_metadata: {}\n'
            '    empty_items: []\n'
            '    enabled: true\n'
            '    timeout: 2.5\n'
            '  remote:\n'
            '    url: "https://example.invalid/mcp?token=URL_SENTINEL"\n'
            '    headers:\n'
            '      Authorization: "HEADER_SENTINEL"\n'
            '    oauth:\n'
            '      enabled: true\n'
            '      credential: "OAUTH_SENTINEL"\n'
            '      flows:\n'
            '        - name: "device"\n'
            '          retries: 2\n'
            '          metadata: {}\n'
            '  disabled:\n'
            '    disabled: true\n'
            'following:\n'
            '  keep: "FOLLOWING_SECTION_SENTINEL"\n').encode()


class HermesHarnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.registry = self.root/'global.json'
        self.doc = document()
        self.doc['profiles']['test']['harness'] = 'hermes'
        self.registry.write_text(canonical(self.doc))
        self.sdk = self.root/'sdk'
        self.ledger = self.root/'ledger.json'

    def config(self, raw=None, name='config.yaml'):
        path = self.root/name
        path.write_bytes(real_yaml() if raw is None else raw)
        return path

    def export(self, path, label):
        plan = self.root/(label+'.plan')
        receipt = self.root/(label+'.receipt')
        command = ['/node', str(Path(interop.__file__).with_name('mcp_server.mjs')),
                   '/sdk', '/python', 'test', str(self.registry)]
        with patch('capreg.runtime.mcp_command', return_value=command):
            interop.plan(path, 'hermes', [self.registry], 'test', self.sdk,
                         self.ledger, plan)
            result = interop.apply(plan, digest(plan), receipt)
        return plan, receipt, result

    def assert_additive(self, before, after):
        start = 0
        while start < min(len(before), len(after)) and before[start] == after[start]:
            start += 1
        tail = 0
        while tail < min(len(before)-start, len(after)-start) and before[-1-tail] == after[-1-tail]:
            tail += 1
        old_end = len(before)-tail if tail else len(before)
        self.assertEqual(before[start:old_end], b'')
        self.assertGreater(len(after), len(before))
        self.assertEqual(after[:start]+after[len(after)-tail if tail else len(after):], before)

    def test_real_shaped_yaml_stdio_http_and_redacted_observation(self):
        raw = real_yaml().replace(
            b'following:\n',
            b'  capability_registry:\n    command: "EXISTING_FACADE_NOT_OBSERVED"\n    args: []\nfollowing:\n')
        parsed = parse_servers(raw)
        self.assertEqual(parsed['local']['args'], ['--config', 'LOCAL_ARG_SENTINEL'])
        self.assertEqual(parsed['local']['env'], {'LOCAL_ENV': 'LOCAL_ENV_SENTINEL'})
        self.assertEqual(parsed['local']['empty_metadata'], {})
        self.assertEqual(parsed['local']['empty_items'], [])
        self.assertIs(parsed['local']['enabled'], True)
        self.assertEqual(parsed['local']['timeout'], 2.5)
        self.assertEqual(parsed['remote']['oauth']['flows'][0]['retries'], 2)
        observed = interop.observed(raw, 'hermes')
        self.assertEqual(set(observed), {'local', 'remote', 'disabled'})
        self.assertNotIn(interop.NAME, observed)
        self.assertEqual(observed['local']['transport'], 'local')
        self.assertEqual(observed['remote']['transport'], 'remote')
        self.assertFalse(observed['disabled']['enabled'])
        for row in observed.values():
            self.assertEqual(set(row), {'sha256', 'transport', 'enabled'})
        text = canonical(observed)
        for sentinel in ('LOCAL_ARG_SENTINEL', 'LOCAL_ENV_SENTINEL', 'URL_SENTINEL',
                         'HEADER_SENTINEL', 'OAUTH_SENTINEL', 'PROVIDER_TOKEN_SENTINEL',
                         'OPERATOR_MODEL_SENTINEL', 'EXISTING_FACADE_NOT_OBSERVED',
                         '/synthetic/local-command', 'https://example.invalid'):
            self.assertNotIn(sentinel, text)

    def test_missing_empty_and_commented_sections_accepted(self):
        for label, raw in (
                ('missing', b'model: "keep"'),
                ('empty-block', b'mcp_servers:\n'),
                ('empty-flow', b'mcp_servers: {}\n'),
                ('spaced-flow', b'mcp_servers: { } # keep inline } brace in comment\n')):
            with self.subTest(label=label):
                after = add_server(raw, ENTRY)
                self.assert_additive(raw, after)
                self.assertEqual(parse_servers(after)[interop.NAME], ENTRY)
                self.assertEqual(add_server(after, ENTRY), after)
        quoted = {'command': '/node', 'args': ['path with # and spaces'], 'env': {}}
        flow = add_server(b'mcp_servers: {}\n', quoted)
        self.assertEqual(parse_servers(flow)[interop.NAME], quoted)
        self.assertEqual(add_server(flow, quoted), flow)
        raw = (b'model: "keep"\r\nmcp_servers:\r\n'
               b'  # retain the commented empty section\r\n'
               b'following:\r\n  keep: true\r\n')
        after = add_server(raw, ENTRY)
        self.assert_additive(raw, after)
        self.assertEqual(after.count(b'\n'), after.count(b'\r\n'))
        self.assertIn(b'  # retain the commented empty section\r\n', after)
        self.assertTrue(after.endswith(b'following:\r\n  keep: true\r\n'))

        path = self.config(raw)
        plan, receipt, _ = self.export(path, 'commented')
        self.assertNotEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                            hashlib.sha256(raw).hexdigest())
        interop.rollback(receipt, digest(receipt))
        self.assertEqual(path.read_bytes(), raw)
        self.assertNotIn('FOLLOWING', plan.read_text())

    def test_bom_rejected_for_block_and_flow_without_writes(self):
        bom = b'\xef\xbb\xbf'
        for label, raw in (
                ('block', bom+b'mcp_servers:\n  one:\n    command: "/one"\n'),
                ('flow', bom+b'mcp_servers: {}\n')):
            with self.subTest(label=label):
                path = self.config(raw, 'bom.yaml')
                for operation in (parse_servers, lambda value: add_server(value, ENTRY)):
                    with self.assertRaises(RegistryError) as caught:
                        operation(raw)
                    self.assertIn('BOM', str(caught.exception))
                    self.assertEqual(path.read_bytes(), raw)

    def test_top_level_opaque_constructs_and_flow_trailing_fail_closed(self):
        generated = add_server(b'mcp_servers: {}\n', ENTRY)+b'  rogue: true\n'
        cases = {
            'unterminated-other-double': b'other: "unterminated\nmcp_servers: {}\n',
            'multiline-other-single': b"other: 'unterminated\nmcp_servers: {}\n",
            'multiline-other-flow': b'other: {\nmcp_servers: {}\n',
            'unterminated-other-flow-quote': b'other: {"key": "unterminated}\nmcp_servers: {}\n',
            'anchored-other-multiline-quote': b'other: &anchor "unterminated\nmcp_servers: {}\n',
            'empty-flow-trailing-map': b'mcp_servers: {}\n  rogue: "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST"\n',
            'empty-flow-trailing-sequence': b'mcp_servers: {}\n  - rogue\n',
            'generated-flow-trailing-map': generated,
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                path = self.config(raw, 'scanner.yaml')
                for operation in (parse_servers, lambda value: add_server(value, ENTRY)):
                    with self.assertRaises(RegistryError) as caught:
                        operation(raw)
                    self.assertNotIn(SECRET, str(caught.exception))
                    self.assertEqual(path.read_bytes(), raw)
        valid = (b'other: {"quoted": "}", "single": \'it\'\'s\', "nested": [1, 2]}\n'
                 b'mcp_servers:\n  one:\n    command: "/one"\n')
        self.assertEqual(parse_servers(valid)['one']['command'], '/one')

    def test_non_two_space_server_children_refuse_insertion(self):
        for indentation in (1, 4):
            with self.subTest(indentation=indentation):
                child = ' '*indentation
                raw = ('mcp_servers:\n'+child+'one:\n'+child+'  command: "/one"\n').encode()
                path = self.config(raw, 'indentation.yaml')
                with self.assertRaises(RegistryError):
                    add_server(raw, ENTRY)
                self.assertEqual(path.read_bytes(), raw)

    def test_sequence_null_siblings_compact_alignment_and_nested_indicators(self):
        valid = (b'mcp_servers:\n  one:\n    command: "/node"\n    args:\n'
                 b'    -\n    - "sibling"\n    oauth:\n      flows:\n'
                 b'        - name: "device"\n          retries: 2\n')
        parsed = parse_servers(valid)
        self.assertEqual(parsed['one']['args'], [None, 'sibling'])
        self.assertEqual(parsed['one']['oauth']['flows'], [{'name': 'device', 'retries': 2}])
        cases = {
            'nested-sequence-item': b'mcp_servers:\n  one:\n    args:\n    - - "nested"\n',
            'nested-sequence-compact-map': b'mcp_servers:\n  one:\n    args:\n    - - key: "nested"\n',
            'inline-nested-sequence': b'mcp_servers:\n  one:\n    args: - "nested"\n',
            'two-space-compact-map': b'mcp_servers:\n  one:\n    args:\n    -  name: "device"\n',
            'tab-compact-map': b'mcp_servers:\n  one:\n    args:\n    -\tname: "device"\n',
            'tab-after-dash-space': b'mcp_servers:\n  one:\n    args:\n    - \tname: "device"\n',
            'misaligned-continuation': b'mcp_servers:\n  one:\n    args:\n    - name: "device"\n       retries: 2\n',
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                path = self.config(raw, 'sequence.yaml')
                for operation in (parse_servers, lambda value: add_server(value, ENTRY)):
                    with self.assertRaises(RegistryError) as caught:
                        operation(raw)
                    if label == 'nested-sequence-compact-map':
                        self.assertEqual(str(caught.exception),
                                         'nested Hermes YAML sequence indicators are unsupported')
                    self.assertEqual(path.read_bytes(), raw)

    def test_plain_indicator_keys_and_empty_facade_env_key_rejected(self):
        cases = {
            'indentless-servers-sequence': b'mcp_servers:\n- one:\n    command: "/node"\n',
            'top-level-sequence-map': b'- item: 1\n',
            'top-level-explicit-key': b'? key: "val"\n',
            'nested-explicit-key': b'mcp_servers:\n  one:\n    ? key: "val"\n',
            'top-level-at-key': b'@key: "val"\n',
            'nested-at-key': b'mcp_servers:\n  one:\n    @key: "val"\n',
            'top-level-backtick-key': b'`key: "val"\n',
            'nested-backtick-key': b'mcp_servers:\n  one:\n    `key: "val"\n',
            'nested-percent-key': b'mcp_servers:\n  one:\n    %key: "val"\n',
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                path = self.config(raw, 'indicator.yaml')
                for operation in (parse_servers, lambda value: add_server(value, ENTRY)):
                    with self.assertRaises(RegistryError):
                        operation(raw)
                    self.assertEqual(path.read_bytes(), raw)

        invalid_facade = {'command': '/node', 'args': [], 'env': {'': '1'}}
        for label, raw in (('block', b'mcp_servers:\n'), ('flow', b'mcp_servers: {}\n')):
            with self.subTest(empty_env_key=label):
                path = self.config(raw, 'empty-env.yaml')
                with self.assertRaises(RegistryError):
                    add_server(raw, invalid_facade)
                self.assertEqual(path.read_bytes(), raw)

    def test_non_bmp_facade_uses_utf8_not_surrogate_escapes(self):
        facade = {'command': '/node', 'args': ['emoji 😀'],
                  'env': {'EMOJI_😀': '値😀'}}
        for raw in (b'mcp_servers:\n', b'mcp_servers: {}\n'):
            with self.subTest(flow=b'{}' in raw):
                after = add_server(raw, facade)
                self.assertIn('😀'.encode(), after)
                self.assertNotIn(b'\\ud83d', after.lower())
                self.assertNotIn(b'\\ude00', after.lower())
                self.assertEqual(parse_servers(after)[interop.NAME], facade)
                self.assertEqual(add_server(after, facade), after)

    def test_duplicate_malformed_and_unsupported_yaml_fails_closed(self):
        cases = {
            'duplicate-server': b'mcp_servers:\n  one: {}\n  one: {}\n',
            'duplicate-nested': b'mcp_servers:\n  one:\n    env:\n      X: "a"\n      X: "b"\n',
            'duplicate-top': b'mcp_servers: {}\nmcp_servers: {}\n',
            'anchor': b'mcp_servers:\n  one:\n    command: &secret "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST"\n',
            'alias': b'mcp_servers:\n  one:\n    command: *secret\n',
            'tag': b'mcp_servers:\n  one:\n    command: !!str "x"\n',
            'merge': b'mcp_servers:\n  one:\n    <<: {}\n',
            'nonempty-flow': b'mcp_servers: {other: {command: "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST"}}\n',
            'nonempty-list-flow': b'mcp_servers:\n  one:\n    args: ["x"]\n',
            'noncanonical-registry-flow': b'mcp_servers: {"capability_registry": {"command": "/node", "args": []}}\n',
            'nonfinite-number': b'mcp_servers:\n  one:\n    timeout: .nan\n',
            'surrogate-string': b'mcp_servers:\n  one:\n    command: "\\uD800"\n',
            'block-scalar': b'mcp_servers:\n  one:\n    command: |\n      secret\n',
            'multi-document': b'---\nmcp_servers: {}\n---\nother: {}\n',
            'directive': b'%YAML 1.2\nmcp_servers: {}\n',
            'bad-indentation': b'mcp_servers:\n  one:\n   command: "x"\n    args: []\n',
            'tabs': b'mcp_servers:\n  one:\n\tcommand: "x"\n',
            'unterminated-double': b'mcp_servers:\n  one:\n    command: "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST\n',
            'unterminated-single': b"mcp_servers:\n  one:\n    command: 'HERMES_SYNTHETIC_SECRET_NEVER_PERSIST\n",
            'wrong-section': b'mcp_servers: []\n',
            'wrong-server': b'mcp_servers:\n  one: true\n',
            'malformed-entry': b'mcp_servers:\n  one:\n    command\n',
            'invalid-utf8': b'mcp_servers:\n  one:\n    command: "\xff"\n',
            'oversized': b'x'*1_000_001,
        }
        for token in ('yes', 'NO', 'On', 'off', 'y', 'N'):
            cases['ambiguous-boolean-'+token] = (
                'mcp_servers:\n  one:\n    enabled: '+token+'\n').encode()
        path = self.root/'invalid.yaml'
        for label, raw in cases.items():
            with self.subTest(label=label):
                path.write_bytes(raw)
                for operation in (parse_servers, lambda value: add_server(value, ENTRY)):
                    with self.assertRaises(RegistryError) as caught:
                        operation(raw)
                    message = str(caught.exception)
                    self.assertNotIn(SECRET, message)
                    self.assertNotIn('other', message)
                    self.assertNotIn('duplicate-top', message)
                    self.assertEqual(path.read_bytes(), raw)

    def test_additive_idempotent_conflict_and_exact_inverse(self):
        raw = (b'model: "keep"\nmcp_servers:\n  existing:\n    command: "/existing"\n'
               b'    args: []\n# boundary comment\nfollowing:\n  keep: true\n')
        after = add_server(raw, ENTRY)
        self.assert_additive(raw, after)
        self.assertLess(after.index(b'  capability_registry:'), after.index(b'following:'))
        self.assertEqual(add_server(after, ENTRY), after)
        foreign = b'mcp_servers:\n  capability_registry:\n    command: "/foreign"\n    args: []\n'
        with self.assertRaises(RegistryError):
            add_server(foreign, ENTRY)
        self.assertEqual(foreign, b'mcp_servers:\n  capability_registry:\n    command: "/foreign"\n    args: []\n')

        path = self.config(raw)
        plan, receipt, _ = self.export(path, 'inverse')
        self.assertEqual(interop.parse(path.read_bytes(), 'hermes')[interop.NAME]['command'], '/node')
        interop.rollback(receipt, digest(receipt))
        self.assertEqual(path.read_bytes(), raw)
        path.write_bytes(after+b'# later native edit\n')
        with self.assertRaises(RegistryError):
            interop.rollback(receipt, digest(receipt))
        self.assertEqual(path.read_bytes(), after+b'# later native edit\n')
        self.assertTrue(plan.is_file())

    def test_plan_apply_rollback_and_profile_scope(self):
        path = self.config()
        plan, receipt, _ = self.export(path, 'profile')
        persisted = plan.read_text()+receipt.read_text()
        for sentinel in ('OPERATOR_MODEL_SENTINEL', 'PROVIDER_TOKEN_SENTINEL',
                         'LOCAL_ENV_SENTINEL', 'HEADER_SENTINEL', 'OAUTH_SENTINEL',
                         'URL_SENTINEL', '/synthetic/local-command',
                         'https://example.invalid/mcp?token=URL_SENTINEL'):
            self.assertNotIn(sentinel, persisted)
        self.assertIn(b'OPERATOR_MODEL_SENTINEL', path.read_bytes())
        interop.rollback(receipt, digest(receipt))

        self.doc['profiles']['test']['harness'] = 'codex'
        self.registry.write_text(canonical(self.doc))
        with patch('capreg.runtime.mcp_command', return_value=['/node', 'server']):
            with self.assertRaisesRegex(RegistryError, 'harness'):
                interop.plan(path, 'hermes', [self.registry], 'test', self.sdk,
                             self.ledger, self.root/'wrong-scope.plan')
        self.assertFalse((self.root/'wrong-scope.plan').exists())

    def test_watcher_malformed_yaml_never_invents_removals(self):
        initial = (b'mcp_servers:\n  one:\n    command: "/initial"\n    args: []\n')
        path = self.config(initial)
        state = self.root/'watch.json'; queue = self.root/'queue'
        watch.init(state, [{'path': str(path), 'harness': 'hermes'}], queue)
        malformed = (
            b'mcp_servers:\n  one:\n    command: &anchor "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST"\n',
            b'\xef\xbb\xbfmcp_servers:\n  one:\n    command: "/bom"\n',
            b'other: "unterminated\nmcp_servers: {}\n',
            b'mcp_servers: {}\n  rogue: true\n',
        )
        for now, raw in enumerate(malformed, 1):
            path.write_bytes(raw)
            result = watch.tick(state, [self.registry], now=now)
            self.assertEqual(result['unavailable'], 1)
            self.assertFalse(result['proposals'])
            self.assertFalse(list(queue.glob('*.json')))
            self.assertNotIn(SECRET, state.read_text())

        edited = (b'mcp_servers:\n  one:\n    command: "/changed"\n    args: []\n'
                  b'  two:\n    url: "https://example.invalid/mcp"\n')
        path.write_bytes(edited)
        self.assertFalse(watch.tick(state, [self.registry], now=10)['proposals'])
        changes = watch.tick(state, [self.registry], now=11)['proposals']
        self.assertEqual(sorted(row['nativeChange'] for row in changes), ['added', 'edited'])
        self.assertFalse(watch.tick(state, [self.registry], now=12)['proposals'])

    def test_config_yaml_import_is_mcp_only_and_redacted(self):
        path = self.config()
        result = import_config(path)
        text = canonical(result)
        self.assertEqual({row['kind'] for row in result['capabilities'].values()}, {'mcp'})
        self.assertNotIn('defaults', result)
        self.assertNotIn('provider.', text)
        self.assertNotIn('model.', text)
        for sentinel in ('OPERATOR_MODEL_SENTINEL', 'PROVIDER_TOKEN_SENTINEL',
                         'LOCAL_ARG_SENTINEL', 'LOCAL_ENV_SENTINEL', 'HEADER_SENTINEL',
                         'OAUTH_SENTINEL', 'URL_SENTINEL', 'FOLLOWING_SECTION_SENTINEL'):
            self.assertNotIn(sentinel, text)
        local = result['capabilities']['mcp.local']
        self.assertEqual(local['provenance']['source'], 'config.yaml')
        omissions = {row['field'] for row in local['omissions']}
        self.assertIn('args', omissions); self.assertIn('env', omissions)
        remote = result['capabilities']['mcp.remote']
        remote_omissions = {row['field'] for row in remote['omissions']}
        self.assertIn('headers', remote_omissions)
        self.assertIn('unrecognized-fields', remote_omissions)
        self.assertIn('url', remote_omissions)
        self.assertTrue(local['enabled'])
        disabled = result['capabilities']['mcp.disabled']
        self.assertFalse(disabled['enabled'])
        self.assertNotIn('omissions', disabled)

        linked = self.root/'settings.json'
        linked.symlink_to(path)
        projected = import_config(linked)
        self.assertEqual({row['kind'] for row in projected['capabilities'].values()}, {'mcp'})
        self.assertEqual(projected['capabilities']['mcp.local']['provenance']['source'], 'settings.json')
        self.assertNotIn('provider.', canonical(projected))
        self.assertNotIn('model.', canonical(projected))

        unsupported = self.root/'config.yml'; unsupported.write_bytes(real_yaml())
        with self.assertRaises(RegistryError):
            import_config(unsupported)
        malformed = self.root/'malformed.yaml'
        malformed.write_bytes(b'mcp_servers:\n  one:\n    command: "HERMES_SYNTHETIC_SECRET_NEVER_PERSIST\n')
        # Only the exact supported filename selects this adapter.
        supported = self.root/'bad'/ 'config.yaml'; supported.parent.mkdir()
        supported.write_bytes(malformed.read_bytes())
        with self.assertRaises(RegistryError) as caught:
            import_config(supported)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_schema_managed_catalog_and_cli_registration(self):
        validate(self.doc)
        self.assertIn('hermes', managed.CLIENTS)
        from capreg.cli import build_parser
        _, commands = build_parser()
        for command in ('local-activate', 'machine-approve', 'machine-status'):
            action = next(action for action in commands[command]._actions
                          if action.dest == 'client')
            self.assertIn('hermes', action.choices)
        prepare = next(action for action in commands['client-prepare']._actions
                       if action.dest == 'client')
        self.assertNotIn('hermes', prepare.choices)
        with patch('capreg.managed.Path.home', return_value=self.root):
            with self.assertRaises(RegistryError):
                managed.local_path(self.root/'.hermes/state.json')
        candidate = catalog.candidate('mcp.native', {
            'kind': 'mcp', 'title': 'Native Hermes', 'portability': 'native-only',
            'nativeHarness': 'hermes'})
        self.assertEqual(candidate['nativeHarness'], 'hermes')
        self.assertIn("'hermes'", Path(interop.__file__).with_name('mcp_server.mjs').read_text())

    def test_static_launcher_and_release_allowlist(self):
        path = Path(__file__).resolve().parents[1]/'capreg/skills/bin/hermes'
        text = path.read_text()
        self.assertIn('# Skillq direct launchers', text)
        self.assertIn('skillq" run hermes "$@"', text)
        self.assertTrue(path.stat().st_mode & 0o100)
        self.assertTrue(release.allowed('capreg/skills/bin/hermes'))
        self.assertFalse(release.allowed('capreg/skills/bin/hermes.py'))
        self.assertFalse(release.allowed('capreg/skills/bin/nested/hermes'))


if __name__ == '__main__':
    unittest.main()
