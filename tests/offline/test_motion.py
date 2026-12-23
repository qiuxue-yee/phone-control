"""The scroll judgement from pictures (phase 5, F): phone_control.motion.scroll_shift on synthetic screens."""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phone_control.motion import scroll_shift  # noqa: E402
from test_watch import frame_of  # noqa: E402

W, H = 640, 480
AREA = (100, 40, 400, 460)


def page(offset: int, header: bool = True, blank: bool = False, seed: int = 3):
    """A list of text-like rows scrolled by OFFSET pixels (content moves up when OFFSET grows); an optional fixed
    header bar at the top of the area that does not move."""
    rng = np.random.default_rng(seed)
    tall = np.full((H * 4, W), 235, np.uint8)
    if not blank:
        for y in range(0, H * 4, 36):
            n = rng.integers(3, 9)
            x = 110
            for _ in range(n):
                w = int(rng.integers(12, 40))
                tall[y + 8:y + 22, x:x + w] = rng.integers(20, 90)
                x += w + int(rng.integers(6, 14))
    g = tall[H + offset:H + offset + H].copy()
    if header:
        g[40:100, :] = 200
        g[60:80, 120:260] = 30
    return g


class Shift(unittest.TestCase):
    def test_moved_down_with_distance(self):
        r = scroll_shift(frame_of(page(0)), frame_of(page(120)), AREA)
        self.assertEqual(r["state"], "moved", r)
        self.assertAlmostEqual(r["shift"], 120, delta=4)
        self.assertGreaterEqual(r["agree"], 0.9)

    def test_moved_up_is_negative(self):
        r = scroll_shift(frame_of(page(200)), frame_of(page(90)), AREA)
        self.assertEqual(r["state"], "moved", r)
        self.assertAlmostEqual(r["shift"], -110, delta=4)

    def test_still(self):
        r = scroll_shift(frame_of(page(50)), frame_of(page(50)), AREA)
        self.assertEqual(r["state"], "still", r)

    def test_bounced_at_the_edge(self):
        r = scroll_shift(frame_of(page(0)), frame_of(page(0)), AREA, during=frame_of(page(60)))
        self.assertEqual(r["state"], "bounced", r)

    def test_blank_area_is_unclear_not_still(self):
        r = scroll_shift(frame_of(page(0, header=False, blank=True)), frame_of(page(80, header=False, blank=True)),
                         AREA)
        self.assertEqual(r["state"], "unclear", r)

    def test_turned_screen_is_unclear(self):
        r = scroll_shift(frame_of(page(0)), frame_of(page(0), rotation=90), AREA)
        self.assertEqual(r["state"], "unclear")

    def test_small_scroll_is_seen(self):
        r = scroll_shift(frame_of(page(0)), frame_of(page(16)), AREA)
        self.assertEqual(r["state"], "moved", r)
        self.assertAlmostEqual(r["shift"], 16, delta=4)


if __name__ == "__main__":
    unittest.main()
