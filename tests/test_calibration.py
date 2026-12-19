import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from console.calibration import Calibration, inspect_marks
from console.visual import theme
from core.reference_frame import load_source
from core.vision.digit_reader import read_digits
from examples.build_calibration import make
from tasks.visual_flow import load_profile


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "样例"
        make(self.folder)

    def test_digit_strings_and_abstention(self):
        for text in ("0", "087", "12345", "67890", "-1", "3.5", "X", ""):
            with self.subTest(text=text):
                im = np.zeros((72, 290, 3), np.uint8)
                cv2.putText(im, text, (10, 52), 0, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
                for frame in (im, 255 - im):
                    self.assertEqual(
                        read_digits(frame), text if text.isdecimal() else None
                    )
        self.assertIsNone(read_digits(None))
        self.assertIsNone(read_digits(np.zeros((0, 0, 3), np.uint8)))
        self.assertIsNone(read_digits(np.zeros((32, 32, 4), np.uint8)))
        gray = np.zeros((72, 160), np.uint8)
        cv2.putText(gray, "42", (16, 52), 0, 1.4, 255, 3, cv2.LINE_AA)
        self.assertEqual(read_digits(gray), "42")

    def test_independent_readout(self):
        frame = load_source(self.folder / "changed.png")
        cfg, markers = load_profile(self.folder / "markers.json")
        results = list(inspect_marks(cfg, markers, frame))
        self.assertEqual([r[3] for r in results], [True, False, True])
        self.assertIn("读到 9", results[1][2])

    def test_drag_save_reload(self):
        try:
            root = tk.Tk()
        except tk.TclError as err:
            self.skipTest(str(err))
        self.addCleanup(root.destroy)
        theme(root)
        view = Calibration(root)
        view.geometry("840x480")
        root.update()
        view.open(str(self.folder / "changed.png"))
        initial_photo = view.photo
        x, y, a, b = map(round, view.bounds((375, 310, 140, 100)))
        view.canvas.event_generate("<ButtonPress-1>", x=a, y=b)
        view.canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.assertIs(view.photo, initial_photo)
        self.assertIn("9", view.detail.cget("text"))
        view.name.insert(0, "count/9")
        profile = self.folder / "new.json"
        with patch(
            "console.calibration.filedialog.asksaveasfilename",
            return_value=str(profile),
        ):
            view.save_button.invoke()
        self.assertTrue(view.results[0][3])
        view.open(self.folder / "reference.png", profile)
        self.assertIsNot(view.photo, initial_photo)
        self.assertFalse(view.results[0][3])
        self.assertIn("冲突", view.results[0][2])
