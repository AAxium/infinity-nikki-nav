"""1080p 原生字形、异常配置与实机输入前的离线拦截。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from core.reference_frame import check_client, load_source
from examples.build_flows import make
from start_flow import Live, Replay, run
from tasks.daily_plan import plan_daily
from tasks.visual_flow import image, load_profile, read_daily
from tools.mark_flow import save_marks


def write(path, frame):
    cv2.imencode(".png", frame)[1].tofile(path)


class HDSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "daily"
        make(self.root, daily=True)
        self.profile = self.root / "profile.json"
        self.cfg, self.m = load_profile(self.profile)
        self.device = Replay(self.root / "frames")

    def panel(self, path, value):
        _, x, y, w, h = self.cfg["markers"]["count/4"]
        raw = cv2.resize(image(path), (1920, 1080), interpolation=cv2.INTER_NEAREST)
        area = raw[2 * y : 2 * (y + h), 2 * x : 2 * (x + w)]
        area[:] = (140, 60, 205)
        cv2.rectangle(area, (3, 3), (2 * w - 4, 2 * h - 4), (250, 230, 225), 4)
        cv2.putText(
            area,
            "Exchange quantity  " + str(value),
            (28, 65),
            0,
            1.15,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        write(path, raw)
        return raw

    def test_wrong_native_quantity_stops_before_exchange(self):
        self.panel(self.root / "reference.png", 4)
        for index in (10, 11):
            self.panel(self.root / "frames" / f"{index:03}.png", 9)
        cfg, markers = load_profile(self.profile)
        with self.assertRaises(ValueError):
            run(cfg, markers, self.device, Mock())
        self.assertEqual([s["action"] for s in self.device.sent], ["click", "key"])

    def test_numeric_noise_and_native_detail(self):
        raw = self.panel(self.root / "reference.png", 4)
        _, markers = load_profile(self.profile)
        self.assertTrue(markers.matches(raw, "count/4"))
        self.assertTrue(markers.matches(cv2.convertScaleAbs(raw, beta=3), "count/4"))
        for bad in (
            cv2.GaussianBlur(raw, (9, 9), 3),
            np.roll(raw, 2, axis=1),
            cv2.convertScaleAbs(raw, beta=30),
        ):
            self.assertFalse(markers.matches(bad, "count/4"))
        # 相邻像素对调后，缩小的画面完全相同，原始像素仍能识别变化。
        changed = raw.reshape(1080, 960, 2, 3)[:, :, ::-1].reshape(raw.shape)
        np.testing.assert_array_equal(
            cv2.resize(changed, (960, 540), interpolation=cv2.INTER_AREA),
            image(self.root / "reference.png"),
        )
        self.assertFalse(markers.matches(changed, "count/4"))

    def test_duplicate_balances_stop_before_first_input(self):
        for name in ("balance/47", "balance/7"):
            self.m.regions[name] = self.m.regions["balance/87"]
        with self.assertRaisesRegex(ValueError, "余额"):
            run(self.cfg, self.m, self.device, Mock())
        self.assertFalse(self.device.sent)

    def test_equipped_alias_stops_before_first_input(self):
        folder = self.root / "pursuit"
        make(folder, pursuit=True)
        cfg, markers = load_profile(folder / "profile.json")
        for name in ("Card", "Claw", "Page1"):
            device = Replay(folder / "frames")
            markers.regions["Equipped"] = markers.regions[name]
            with self.assertRaisesRegex(ValueError, "独立"):
                run(cfg, markers, device, Mock(), prepare_only=True)
            self.assertFalse(device.sent)

    def test_stock_zero_needs_ninth_box_and_survives_roundtrip(self):
        path = self.root / "frames/000.png"
        data = read_daily(self.cfg["daily"], self.m, image(path))
        data["stock_units"] = 0
        boxes = {
            k: self.cfg["markers"][k][1:]
            for k in ["score", "balance/87", *map(str, range(6))]
        }
        out = self.root / "calibration.json"
        with self.assertRaisesRegex(ValueError, "库存"):
            save_marks(out, path, boxes, data)
        self.assertFalse(out.exists())
        frame = cv2.resize(image(path), (1920, 1080), interpolation=cv2.INTER_NEAREST)
        cv2.putText(frame, "0", (1000, 120), 0, 1.5, (255, 255, 255), 3)
        write(path, frame)
        boxes["stock0"] = [490, 35, 40, 36]
        save_marks(out, path, boxes, data)
        cfg, markers = load_profile(out)
        result = read_daily(cfg["daily"], markers, load_source(path))
        self.assertEqual(result, data)
        self.assertEqual(plan_daily(result)["best"]["exchange_units"], 0)

    def test_client_gate(self):
        check_client((1920, 1080), payment=True)
        check_client((1280, 720))
        for size in ((1920, 1200), (1918, 1080), (800, 450)):
            with self.assertRaises(ValueError):
                check_client(size)
        capture = Mock()
        packet = capture.capture.return_value
        packet.client_rect = capture.locator.locate.return_value.client_rect
        packet.raw_size = (1280, 720)
        with patch("start_flow.Win32KeyboardDriver"):
            live = Live(capture, Mock(is_stopped=False))
            with self.assertRaisesRegex(ValueError, "1920"):
                run(self.cfg, self.m, live, Mock())
            packet.raw_size = (1920, 1080)
            packet.raw_bgr = cv2.resize(
                image(self.root / "frames/000.png"),
                (1920, 1080),
                interpolation=cv2.INTER_NEAREST,
            )
            with self.assertRaisesRegex(ValueError, "原图"):
                run(self.cfg, self.m, live, Mock())
