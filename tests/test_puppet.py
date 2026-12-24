"""只验证立绘渲染，不依赖桌面环境。"""

import unittest

from PIL import Image, ImageChops

from console.eyelids import blink
from console.portrait import ART, LOOKS
from console.puppet import Puppet, eyelid


class PuppetTest(unittest.TestCase):
    def test_eye_region_resets_after_blink(self):
        name, width, top = LOOKS[0]
        with Image.open(ART / (name + '.png')) as src:
            size = (width, 664 - top)
            tex = src.resize(size, box=(0, 0, src.width, src.width * size[1] / width))
            rig = Puppet(name, tex, size)
        self.assertFalse(rig._roi_overlap)
        rig.render(1.65)
        self.assertTrue(rig._eye_dirty)
        rig.render(2.5)
        self.assertFalse(rig._eye_dirty)

    def test_blink_and_motion(self):
        self.assertEqual(eyelid(0), 0)
        self.assertEqual(eyelid(1.65), 1)
        self.assertEqual(eyelid(1.9), 0)
        for name, width, top in LOOKS:
            with self.subTest(name=name), Image.open(ART / (name + '.png')) as source:
                size = width, 664 - top
                image = source.resize(size, box=(0, 0, source.width, source.width * size[1] / width))
                closed = image.copy()
                blink(closed, name, 1)
                diff = ImageChops.difference(image, closed).getbbox(alpha_only=False)
                self.assertIsNotNone(diff)
                self.assertGreater(diff[1], 190)
                self.assertLess(diff[3], 330)
                rig = Puppet(name, image, size)
                a, b = rig.render(.6), rig.render(2.65)
                self.assertEqual(a.size, size)
                self.assertEqual(a.mode, 'RGBA')
                self.assertNotEqual(a.crop((0, 410, width, 625)), b.crop((0, 410, width, 625)))

    def test_high_dpi_limits_work_grid_only(self):
        with Image.open(ART / 'starlight.png') as source:
            rig = Puppet('starlight', source, (964, 1466))
            self.assertEqual(rig.grid_size[0], 720)
            self.assertEqual(rig.render(1.65).size, (964, 1466))
