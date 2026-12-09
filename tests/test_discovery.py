"""Unified runtime discovery tests: ranking, scope, and no hidden exposure."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capreg.bundled_skillq import bundled_contract
from capreg.core import RegistryError
from capreg.discovery import search_exposed
from capreg.runtime import call_tool


class DiscoveryTests(unittest.TestCase):
    def test_rank_exposed_kinds_and_keep_payload_small(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'SKILL.md'
            path.write_text('---\nname: reports\ndescription: Extract PDF tables\n---\nBODY_ONLY_SECRET_MARKER')
            caps = {
                'skill.report': {'kind': 'skill', 'title': 'Reports', 'locator': 'file:' + str(path)},
                'mcp.docs': {'kind': 'mcp', 'title': 'Document service', 'tools': ['extract_pdf']},
                'cli.git': {'kind': 'cli', 'title': 'Git', 'operations': {'head': {}}},
            }
            result = search_exposed(caps, 'extract PDF')
            self.assertEqual({x['id'] for x in result['capabilities']}, {'skill.report', 'mcp.docs'})
            self.assertNotIn('BODY_ONLY_SECRET_MARKER', json.dumps(result))
            self.assertNotIn(str(path), json.dumps(result))
            self.assertFalse(search_exposed(caps, 'BODY_ONLY_SECRET_MARKER')['capabilities'])
            self.assertEqual(search_exposed(caps, '', 1)['capabilities'][0]['id'], 'cli.git')
            self.assertEqual(len(search_exposed(caps, '')['capabilities']), 3)
            with self.assertRaises(RegistryError):
                search_exposed(caps, '', True)

    def test_bundled_skill_search_cannot_reveal_unexposed_sibling(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            library = root / 'library'
            library.mkdir()
            for name, description in [('allowed', 'Parse spreadsheets'), ('hidden', 'Private payroll')]:
                p = library / name
                p.mkdir()
                (p / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: {description}\n---\nInstructions')
            config = root / 'config.json'
            config.write_text(json.dumps({'roots': [{'name': 'agents', 'path': str(library)}]}))
            contract = root / 'contract.json'
            contract.write_text(json.dumps(bundled_contract(str(config), str(root))))
            caps = {'skill.allowed': {'kind': 'skill', 'title': 'Allowed',
                    'locator': 'skillq:agents/allowed', 'skillqContract': str(contract)}}
            # Runtime itself passes only the exposed capability map into ranking.
            with patch('capreg.runtime.exposed', return_value=caps):
                found = call_tool({}, 'fixture', 'capability_search', {'query': 'spreadsheets'})
                self.assertEqual([x['id'] for x in found['capabilities']], ['skill.allowed'])
                self.assertFalse(call_tool({}, 'fixture', 'capability_search', {'query': 'payroll'})['capabilities'])
                with self.assertRaises(RegistryError):
                    call_tool({}, 'fixture', 'skill_read', {'id': 'skill.hidden'})

    def test_ranked_results_are_bounded(self):
        caps = {f'cli.tool{i}': {'kind': 'cli', 'title': 'PDF tool'} for i in range(12)}
        self.assertEqual(len(search_exposed(caps, 'PDF')['capabilities']), 6)
        self.assertEqual(len(search_exposed(caps, 'PDF', 10)['capabilities']), 10)


if __name__ == '__main__':
    unittest.main()
