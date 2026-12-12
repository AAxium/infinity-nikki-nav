import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from core.mapping.region import resolve_region_dir

ROOT = Path(__file__).resolve().parents[1]


class PursuitMapTests(unittest.TestCase):
    def test_region_selection_override_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'village'
            folder.mkdir()
            (folder / '_manifest.json').write_text(json.dumps({'region_id': 'village'}))
            shutil.copy(ROOT / 'maps/star_sea/_map-frame.png', folder)
            self.assertEqual(resolve_region_dir('village', root), folder)
            self.assertEqual(resolve_region_dir('village', root / 'elsewhere', folder), folder)
            with self.assertRaises(ValueError):
                resolve_region_dir('crown', root, folder)
            (folder / '_map-frame.png').write_bytes(b'broken')
            with self.assertRaises(ValueError):
                resolve_region_dir('village', root)

    def test_missing_region_never_falls_back_or_opens_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'nav.db'
            video = str(Path(tmp) / 'test.mp4')
            for command in [
                ['start_nav.py', '--dry-run', '--region', 'missing'],
                ['tools/learn_from_video.py', '--video', video, '--region', 'missing'],
                ['tools/learn_from_video.py', '--video', video, '--regions', 'star_sea,missing'],
            ]:
                with self.subTest(command=command):
                    proc = subprocess.run([sys.executable, *command, '--db', str(db)], cwd=ROOT,
                                          capture_output=True, timeout=15)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn(b'missing', proc.stderr)
                    self.assertFalse(db.exists())
