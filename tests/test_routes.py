"""星海参考底图、流转之柱与追寻路线资产的离线校验。

这些测试不启动游戏、不启动浏览器，验证 routes/ 下仍在使用的基础资产：
  1. 锚点表（routes/_stations.json）为合法 UTF-8 JSON，与底图传送塔位置一致（±14px）；
  2. 参考底图（routes/_map-frame.png）尺寸与坐标往返转换准确；
  3. 清单（routes/_manifest.json）与星光追寻路线/手册资产（pursuit.json、starlight_pursuit.html）格式完整。

跑法：
    .venv\\Scripts\\python.exe -m unittest tests.test_routes -v
"""
import json
import math
import sys
import unittest
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import map_frame  # noqa: E402

ROUTES = ROOT / 'routes'
CODES = [f'P{i}' for i in range(1, 9)]

# 底图上量到的传送塔绝对坐标（读自 routes/_map-frame.png，单位：960 宽帧像素）
SPIRE_PIXELS = {
    '晶簇之谷': (370.0, 172.0),
    '繁星之滨': (598.0, 195.0),
    '无界枢纽': (254.0, 398.0),
    '主岛': (682.0, 378.0),
    '海滩': (762.0, 477.0),
}


class StationsTest(unittest.TestCase):
    def test_stations_match_measured_spire_pixels(self):
        stations = map_frame.load_stations()
        for name, pixel in SPIRE_PIXELS.items():
            with self.subTest(name=name):
                self.assertIn(name, stations)
                projected = map_frame.to_frame(stations[name])
                self.assertLess(math.dist(projected, pixel), 14,
                                f'{name} 投影到 {projected}，实测塔在 {pixel}')

    def test_stations_file_is_utf8_json(self):
        path = ROUTES / '_stations.json'
        self.assertTrue(path.is_file())
        raw = path.read_bytes()
        self.assertNotEqual(raw[:3], b'\xef\xbb\xbf')
        data = json.loads(raw.decode('utf-8'))
        self.assertEqual(set(data), set(SPIRE_PIXELS))


class FrameTest(unittest.TestCase):
    def test_frame_image_and_size(self):
        path = map_frame.frame_path()
        self.assertTrue(path.is_file(), '缺少 routes/_map-frame.png')
        frame = cv2.imread(str(path))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[1], map_frame.FRAME_WIDTH)
        self.assertEqual(frame.shape[0], map_frame.FRAME_HEIGHT)

    def test_origin_round_trip(self):
        for point in ((0, 0), (-283, 24), (145, 2), (225, 104)):
            frame = map_frame.to_frame(point)
            back = map_frame.to_offset(frame)
            with self.subTest(point=point):
                self.assertAlmostEqual(back[0], point[0], places=1)
                self.assertAlmostEqual(back[1], point[1], places=1)

    def test_info_reports_availability(self):
        info = map_frame.info()
        self.assertTrue(info['available'])
        self.assertEqual(info['file'], '_map-frame.png')
        self.assertEqual(info['url'], '/api/map/frame')


class ManifestTest(unittest.TestCase):
    def test_manifest_is_valid_utf8_metadata(self):
        path = ROUTES / '_manifest.json'
        self.assertTrue(path.is_file(), '缺少 routes/_manifest.json')
        raw = path.read_bytes()
        self.assertNotEqual(raw[:3], b'\xef\xbb\xbf')
        data = json.loads(raw.decode('utf-8'))
        self.assertEqual(set(data), set(CODES))
        for code, entry in data.items():
            with self.subTest(code=code):
                self.assertTrue(entry.get('title'))
                self.assertIn(entry.get('region'), SPIRE_PIXELS)
                self.assertEqual(entry.get('status'), 'calibrated')
                self.assertGreater(entry.get('waypoint_count', 0), 0)
                self.assertGreater(entry.get('leg_count', 0), 0)

    def test_pursuit_assets_are_valid(self):
        pursuit_path = ROUTES / 'pursuit.json'
        self.assertTrue(pursuit_path.is_file(), '缺少 routes/pursuit.json')
        raw = pursuit_path.read_bytes()
        self.assertNotEqual(raw[:3], b'\xef\xbb\xbf')
        pursuit = json.loads(raw.decode('utf-8'))
        self.assertIsInstance(pursuit.get('abilities'), dict)
        self.assertTrue(pursuit['abilities'])
        self.assertIsInstance(pursuit.get('routes'), dict)
        self.assertTrue(pursuit['routes'])

        manual_path = ROUTES / 'starlight_pursuit.html'
        self.assertTrue(manual_path.is_file(), '缺少 routes/starlight_pursuit.html')
        html = manual_path.read_text(encoding='utf-8')
        self.assertIn('<html', html.lower())


if __name__ == '__main__':
    unittest.main(verbosity=2)
