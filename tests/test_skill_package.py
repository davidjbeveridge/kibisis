import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from capreg.core import RegistryError
from capreg.skill_package import export_package, inspect_package, stage_package


class SkillPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.skill = self.root / 'my-skill'
        self.skill.mkdir()
        self.body = self.skill / 'SKILL.md'
        self.body.write_text('---\nname: my-skill\ndescription: Reviewed workflow\n---\nInstructions.\n')
        self.body.chmod(0o644)
        self.script = self.skill / 'run.sh'
        self.script.write_text('#!/bin/sh\nprintf hello\n')
        self.script.chmod(0o755)
        self.cache = self.root / '.cache'
        self.cache.mkdir(mode=0o700)

    def test_deterministic_export_and_exact_review_stage(self):
        a = self.root / 'one.zip'
        b = self.root / 'two.zip'
        result = export_package(self.skill, a)
        self.assertEqual(result['sha256'], export_package(self.skill, b)['sha256'])
        self.assertEqual(stat.S_IMODE(a.stat().st_mode), 0o600)
        self.assertEqual(inspect_package(a)['manifest'], result['manifest'])
        target = self.cache / 'review'
        staged = stage_package(a, result['sha256'], target)
        self.assertFalse(staged['activated'])
        self.assertFalse(staged['installed'])
        self.assertEqual((target / self.skill.name / 'SKILL.md').read_bytes(), self.body.read_bytes())
        copied = target / self.skill.name / 'run.sh'
        self.assertEqual(copied.read_bytes(), self.script.read_bytes())
        self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o755)
        with self.assertRaises(RegistryError):
            stage_package(a, result['sha256'], target)

    def test_unreviewed_or_live_destination_is_refused(self):
        archive = self.root / 'package.zip'
        result = export_package(self.skill, archive)
        target = self.cache / 'review'
        with self.assertRaises(RegistryError):
            stage_package(archive, '0' * 64, target)
        self.assertFalse(target.exists())
        with self.assertRaises(RegistryError):
            stage_package(archive, result['sha256'], self.root / 'live')
        self.assertFalse((self.root / 'live').exists())

    def test_links_and_known_credential_paths_are_refused(self):
        (self.skill / 'link').symlink_to(self.body)
        with self.assertRaises(RegistryError):
            export_package(self.skill, self.root / 'link.zip')
        (self.skill / 'link').unlink()
        (self.skill / '.env').write_text('DO_NOT_SHARE=example')
        with self.assertRaises(RegistryError):
            export_package(self.skill, self.root / 'secret.zip')

    def test_tampered_resource_and_path_traversal_refused_even_with_archive_hash(self):
        archive = self.root / 'package.zip'
        export_package(self.skill, archive)
        broken = self.root / 'broken.zip'
        with zipfile.ZipFile(archive) as src, zipfile.ZipFile(broken, 'w') as dst:
            for item in src.infolist():
                dst.writestr(item, b'tampered' if item.filename == 'files/run.sh' else src.read(item))
        sha = hashlib.sha256(broken.read_bytes()).hexdigest()
        with self.assertRaises(RegistryError):
            stage_package(broken, sha, self.cache / 'broken')
        self.assertFalse((self.cache / 'broken').exists())
        evil = self.root / 'evil.zip'
        with zipfile.ZipFile(archive) as src, zipfile.ZipFile(evil, 'w') as dst:
            for item in src.infolist():
                raw = src.read(item)
                if item.filename == 'manifest.json':
                    manifest = json.loads(raw)
                    manifest['files']['../escape'] = manifest['files'].pop('run.sh')
                    raw = json.dumps(manifest).encode()
                elif item.filename == 'files/run.sh':
                    item.filename = 'files/../escape'
                dst.writestr(item, raw)
        sha = hashlib.sha256(evil.read_bytes()).hexdigest()
        with self.assertRaises(RegistryError):
            stage_package(evil, sha, self.cache / 'evil')
        self.assertFalse((self.cache / 'evil').exists())


if __name__ == '__main__':
    unittest.main()
