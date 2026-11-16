"""Regression fixtures for third-party projection; no private source is read.

Run: python -m unittest discover -s tools/export -p test_third_party_projection.py
"""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


EXPORT = Path(__file__).resolve().parent
SHELL = shutil.which('pwsh') or shutil.which('powershell')


@unittest.skipUnless(SHELL, 'PowerShell is required for the real exporter fixture')
class ThirdPartyProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='third-party-projection-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.public = self.root / 'public'
        export = self.public / 'tools/export'
        export.mkdir(parents=True)
        shutil.copy2(EXPORT / 'publish_oss.ps1', export)
        manifest = json.loads((EXPORT / 'projection.manifest.json').read_text('utf-8'))
        manifest.update(source_root='../private', local_excludes_file=None,
                        require_local_excludes=False, trim=[])
        manifest['secret_scan'].update(local_patterns_file=None, require_local=False)
        (export / 'projection.manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.catalogue = self.root / 'private/source/src/mind/third_party'
        self.catalogue.mkdir(parents=True)
        self.notices = self.catalogue / 'NOTICES.md'
        self.notices.write_text('Synthetic fixture: license notices retained byte for byte.\n', encoding='utf-8')
        (self.catalogue / 'example.py').write_text('# Synthetic fixture only\nVALUE = 1\n', encoding='utf-8')
        cache = self.catalogue / '__pycache__'
        cache.mkdir()
        (cache / 'example.pyc').write_bytes(b'not for projection')
        (self.catalogue.parent / 'private_synthetic.txt').write_text('not selected', encoding='utf-8')
        self.notice = self.public / 'NOTICE'
        self.base_notice = 'Koan\nExisting copyright and trademark notices.\n'
        self.notice.write_text(self.base_notice, encoding='utf-8')
        self.command = [SHELL, '-NoProfile', '-ExecutionPolicy', 'Bypass',
                        '-File', str(export / 'publish_oss.ps1')]

    def run_export(self, *args, success=True):
        result = subprocess.run(self.command + list(args), capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_dry_run_copy_notice_and_idempotence(self):
        self.run_export('-DryRun')
        self.assertEqual(self.notice.read_text('utf-8'), self.base_notice)
        self.assertFalse((self.public / 'source').exists())
        self.run_export('-Force')
        copied = self.public / 'source/src/mind/third_party'
        self.assertEqual((copied / 'example.py').read_bytes(), (self.catalogue / 'example.py').read_bytes())
        self.assertEqual((copied / 'NOTICES.md').read_bytes(), self.notices.read_bytes())
        self.assertFalse((copied / '__pycache__').exists())
        self.assertFalse((copied.parent / 'private_synthetic.txt').exists())
        notice = self.notice.read_text('utf-8')
        self.assertTrue(notice.startswith(self.base_notice.rstrip()))
        self.assertIn('Third-party code', notice)
        link = 'source/src/mind/third_party/NOTICES.md'
        self.assertIn(link, notice)
        self.assertTrue((self.public / link).is_file())
        self.run_export('-Force')
        self.assertEqual(self.notice.read_text('utf-8'), notice)

    def test_missing_notices_refuses_before_writing(self):
        self.notices.unlink()
        result = self.run_export('-Force', success=False)
        self.assertIn('Third-party code selected without', result.stderr)
        self.assertFalse((self.public / 'source').exists())
        self.assertEqual(self.notice.read_text('utf-8'), self.base_notice)

    def test_secret_refuses_before_notice_or_copy(self):
        (self.catalogue / 'example.py').write_text('# BEGIN RSA PRIVATE KEY\n', encoding='utf-8')
        self.run_export('-Force', success=False)
        self.assertFalse((self.public / 'source').exists())
        self.assertEqual(self.notice.read_text('utf-8'), self.base_notice)


if __name__ == '__main__':
    unittest.main()
