"""只读地图体检及独立命令行入口。"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np

from core.mapping.audit import audit_maps

ROOT = Path(__file__).resolve().parents[1]


class MapAuditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / '模拟'
        self.folder.mkdir()
        self.png = self.folder / '_map-frame.png'
        self.manifest = self.folder / '_manifest.json'
        self.stations = self.folder / '_stations.json'
        cv2.imencode('.png', np.zeros((16, 20, 3), dtype=np.uint8))[1].tofile(self.png)
        self.meta = dict(region_id='模拟', width=20, height=16, origin=[10, 8], scale_x=2, scale_y=-1)
        self.write(self.meta)

    def write(self, meta):
        self.manifest.write_text(json.dumps(meta), encoding='utf-8')

    def test_project_maps_and_raw_exclusion(self):
        report = audit_maps(ROOT / 'maps')
        indexed = {item['region']: item for item in report['maps']}
        self.assertEqual(indexed['star_sea']['size'], [960, 495])
        self.assertEqual(indexed['star_sea']['stations'], 5)
        self.assertTrue(indexed['wishfield']['placeholder'])
        self.assertTrue(any('wishfield' in note for note in report['warnings']))
        (self.root / 'raw').mkdir()
        self.assertTrue(audit_maps(self.root)['ok'])

    def test_station_bounds_duplicate_names_and_non_finite_values(self):
        self.stations.write_text('{"A":[-20,8],"B":[19.5,-7]}', encoding='utf-8')
        self.assertTrue(audit_maps(self.root)['ok'])
        for item in ('{"A":[20,0]}', '{"A":[0,-8]}', '{"A":[0,NaN]}', '{"A":[0,true]}',
                     '{"A":[0,0],"A":[0,1]}', '{"":[0,1]}', '[]'):
            with self.subTest(item=item):
                self.stations.write_text(item, encoding='utf-8')
                self.assertFalse(audit_maps(self.root)['ok'])

    def test_station_objects_use_the_same_projection_as_navigation(self):
        self.stations.write_text('{"A":{"x":-20,"y":8},"B":{"px":19,"py":15}}', encoding='utf-8')
        self.assertTrue(audit_maps(self.root)['ok'])
        for item in ('{"A":{"px":20,"py":1}}', '{"A":{"x":0,"y":9}}', '{"A":{"px":null,"py":0}}',
                     '{"A":{"x":0,"y":0,"teleport_cost_sec":-2}}'):
            with self.subTest(item=item):
                self.stations.write_text(item, encoding='utf-8')
                self.assertFalse(audit_maps(self.root)['ok'])

    def test_cli_checks_bundled_resources_without_loading_a_database(self):
        db = self.root / 'never.db'
        result = subprocess.run(
            [sys.executable, str(ROOT / 'start_nav.py'), '--check-maps', '--maps-root', str(ROOT / 'maps'),
             '--learned-json', str(ROOT / 'examples' / 'offline_world.json'), '--db', str(db)],
            cwd=self.root, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['resources']['valid_by_region'], {'wishfield': 2})
        self.assertEqual(report['resources']['invalid'], 0)
        self.assertFalse(db.exists())

    def test_point_errors_do_not_hide_later_records_or_modify_input(self):
        point = dict(node_id='a', region_id='模拟', material_type='sample', x=0, y=0)
        patches = [dict(region_id='absent'), dict(x=20), dict(y=-8), dict(confidence=2),
                   dict(est_qty=0), dict(material_type=''), dict(x=float('nan'))]
        items = [point, point] + [point | dict(node_id=str(i)) | patch for i, patch in enumerate(patches)]
        items += [None, dict(node_id='last', material_type='sample', x=0, y=0)]
        path = self.root / 'points.json'
        source = json.dumps(dict(schema_version='learned_world_v1', resources=items))
        path.write_text(source, encoding='utf-8')
        report = audit_maps(self.root, path, fallback='模拟')
        self.assertFalse(report['ok'])
        self.assertEqual(report['resources']['invalid'], 9)
        self.assertEqual(report['resources']['valid_by_region'], {'模拟': 2})
        self.assertIn('resources[1]', report['resources']['issues'][0])
        self.assertEqual(path.read_text(encoding='utf-8'), source)

    def test_resource_validation_uses_importer_encoding_and_limits_error_details(self):
        path = self.root / 'points.json'
        raw = json.dumps({'resources': [None] * 25})
        path.write_text(raw, encoding='utf-8-sig')
        self.assertFalse(audit_maps(self.root, path)['ok'])
        path.write_text(raw, encoding='utf-8')
        report = audit_maps(self.root, path)
        self.assertEqual(report['resources']['invalid'], 25)
        self.assertEqual(len(report['resources']['issues']), 20)

    def test_reject_unusable_manifest_or_image(self):
        for patch in (dict(file='../alt.png'), dict(region_id='other'), dict(height=17),
                      dict(origin=[1]), dict(scale_x=0), dict(world_height=-1),
                      dict(minimap_scale=float('inf')), dict(origin=[0, float('nan')])):
            with self.subTest(patch=patch):
                self.write(self.meta | patch)
                self.assertFalse(audit_maps(self.root)['ok'])
        self.write(self.meta)
        self.png.write_bytes(b'corrupt')
        self.assertFalse(audit_maps(self.root)['ok'])

    def test_scan_aggregates_problems_and_cli_keeps_database_absent(self):
        other = self.root / 'mirror'
        shutil.copytree(self.folder, other)
        (other / '_manifest.json').write_text('{"region_id":"mirror"}', encoding='utf-8')
        (self.root / 'missing').mkdir()
        result = subprocess.run(
            [sys.executable, str(ROOT / 'start_nav.py'), '--check-maps', '--maps-root', str(self.root)],
            cwd=self.root, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['ok'])
        self.assertEqual(len(report['maps']), 2)
        self.assertTrue(any('重复底图' in s for s in report['errors']))
        self.assertTrue(any('missing' in s for s in report['errors']))
        self.assertFalse((self.root / 'data').exists())
