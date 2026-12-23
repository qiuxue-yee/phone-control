import os
import queue
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

from capture import Laser, Locator, PageNotMatched
from delivery import packet
from fixtures import exam, frames
from paper import read


def collect(sequence):
    detector = Laser()
    return [hit for i, pic in enumerate(sequence) if (hit := detector.feed(pic, 0.15 * i))]


def screenshot_check(path):
    """Original screenshot pixels for the active frame, synthetic idle and fade."""
    with Image.open(path) as source:
        active = source.convert("RGB")
    assert active.size == (1554, 1080)
    idle = active.copy()
    ImageDraw.Draw(idle).rectangle((540, 230, 835, 491), fill="white")
    for factor in (1, 0.75, 0.5, 0.33):
        size = tuple(int(x * factor) for x in active.size)
        off, on = idle.resize(size), active.resize(size)
        hits = collect([off, on, on, on, off, off])
        assert len(hits) == 1
        assert all(abs(v / factor - u) < 5 for v, u in zip(hits[0][1], (563, 250, 810, 483)))
        assert not collect([on, on, on])
        fade = [Image.blend(off, on, value / 10) for value in range(9, -1, -1)]
        assert len(collect([off, on, on, *fade])) == 1
        print("截图原像素 + 模拟消退", factor, hits[0][1])


class Study(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        exam(cls.root / "exam.pdf")
        cls.doc = read(cls.root / "exam.pdf")
        cls.loc = Locator(cls.doc)
        cls.seq = list(frames(cls.doc))

    @classmethod
    def tearDownClass(cls):
        cls.doc.close()
        cls.tmp.cleanup()


    def test_static_ink_scroll_and_rotation(self):
        base = self.seq[0]
        self.assertFalse(collect([base] * 5))
        self.assertFalse(collect(self.seq[:6]))
        self.assertFalse(collect([base, self.seq[4], ImageChops.offset(base, 0, 70), base]))
        self.assertFalse(collect([base, self.seq[4], base.rotate(90, expand=True), base]))
        pen = base.copy()
        ImageDraw.Draw(pen).ellipse((120, 100, 350, 330), outline="red", width=10)
        self.assertFalse(collect([base, pen, pen, base]))

    def test_blank_and_manual(self):
        base = Image.new("RGB", (720, 450), "white")
        active = base.copy()
        draw = ImageDraw.Draw(active)
        draw.ellipse((100, 120, 400, 380), outline="#eb2020", width=16)
        draw.ellipse((106, 126, 394, 374), outline="white", width=4)
        (hit,) = collect([base, active, active, base, base])
        with self.assertRaises(PageNotMatched):            # nothing printed in sight: no page is named
            self.loc.align(hit[0])

    def test_thick_small_laser(self):
        base = Image.new("RGB", (720, 500), "white")
        active = base.copy()
        pen = ImageDraw.Draw(active)
        pen.ellipse((380, 195, 432, 241), outline="red", width=16)
        pen.ellipse((387, 202, 425, 234), outline="white", width=2)
        detector = Laser()
        self.assertEqual(
            sum(
                len(detector.feed_all(pic, i * 0.15))
                for i, pic in enumerate((base, active, active, base))
            ),
            1,
        )

    def test_camera_noise_and_nearby_circles(self):
        base = Image.new("RGB", (2360, 1640), "white")
        ImageDraw.Draw(base).ellipse((1896, 926, 2010, 970), outline=(225, 150, 150), width=12)
        pulse = base.copy()
        ImageDraw.Draw(pulse).ellipse((1896, 926, 2010, 970), outline=(225, 125, 125), width=12)
        self.assertFalse(collect([base, pulse, pulse, base, pulse, base]))
        one = base.copy()
        ImageDraw.Draw(one).ellipse((200, 300, 590, 670), outline="red", width=18)
        ImageDraw.Draw(one).ellipse((207, 307, 583, 663), outline="white", width=5)
        two = one.copy()
        ImageDraw.Draw(two).ellipse((900, 300, 1290, 670), outline="red", width=18)
        ImageDraw.Draw(two).ellipse((907, 307, 1283, 663), outline="white", width=5)
        detector = Laser()
        hits = []
        for i, pic in enumerate((base, one, two, two, base, base)):
            hits.extend(detector.feed_all(pic, 0.2 * i))
        self.assertEqual(len(hits), 2)

    @unittest.skipUnless(os.environ.get("STUDY_MARGIN_SAMPLE"), "可选的小圈截图")
    def test_margin_photo(self):
        from context_pack import assemble
        from margin import screenshot
        from notebook import Notebook

        with Image.open(os.environ["STUDY_MARGIN_SAMPLE"]) as f:
            active = f.convert("RGB")
        resting = active.copy()
        ImageDraw.Draw(resting).rectangle((1355, 526, 1465, 644), fill="white")
        for size in (active.size, (2360, 1640)):
            off, on = resting.resize(size), active.resize(size)
            (hit,) = collect([off, on, on, off, off])
            text, pics, local = assemble(Notebook(), *hit)
            self.assertTrue(local)
            self.assertIn("2(a)", text)
            self.assertGreater(pics[0].height, 750)
            self.assertGreater(pics[0].width, 1380)
        book = Notebook()
        book.observe(resting.crop((58, 151, 1497, 820)))
        low = resting.crop((58, 550, 1497, 1080))
        text, pics, local = assemble(book, low, (1270, 450, 1330, 526))
        self.assertIn("2(c)", text)
        self.assertIn("Problem 1", text)
        self.assertTrue(local)
        self.assertEqual(len(book.sheets), 1)
        self.assertGreater(pics[0].height, 750)
        text, pics, local = assemble(book, low, (65, 290, 130, 360))
        self.assertIn("2(b)", text)
        self.assertGreater(pics[0].height, 750)
        self.assertIn("2(a)", screenshot(active)[0])


    def test_reader_contract(self):
        import phone_control

        from live import camera

        im = self.seq[0]
        geom = {"size": im.size, "rotation": 0, "epoch": 1}
        frame = SimpleNamespace(**geom, t_recv=0, crop=im.crop)
        samples = [
            SimpleNamespace(**geom, image=p, t_recv=i * 0.2) for i, p in enumerate(self.seq[1:], 1)
        ]

        class Watch:
            def __iter__(self):
                return self

            def __next__(self):
                if not samples:
                    stop.set()
                    raise StopIteration
                return samples.pop(0)

            def stats(self):
                return {}

        mock = SimpleNamespace(latest=lambda: frame, wait_frame=lambda timeout: frame,
                               watch_region=lambda *a, **kw: nullcontext(Watch()))
        events = queue.Queue()
        stop = threading.Event()
        with patch.object(phone_control.Device, "connect", return_value=nullcontext(mock)) as connect:
            camera(events, stop, threading.Event())
            connect.assert_called_once_with(read_only=True)
        boxes = [item[1] for item in events.queue]
        # The first settled page goes to stitching, then exactly one circle.
        self.assertEqual(sum(b is None for b in boxes), 1)
        self.assertEqual(sum(b is not None for b in boxes), 1)

    def test_compressed_zoom(self):
        import io

        buf = io.BytesIO()
        self.seq[0].resize((920, 690)).save(buf, format="JPEG", quality=78)
        with Image.open(buf) as im:
            page, m = self.loc.align(im)
        self.assertEqual(page, 3)
        self.assertAlmostEqual(m[1, 1] * 345 + m[1, 2], 365 + 345 / 2, delta=1)      # half a point per pixel

    @unittest.skipUnless(os.environ.get("STUDY_SCREENSHOT"), "可选的本地激光笔截图")
    def test_screenshot(self):
        screenshot_check(os.environ["STUDY_SCREENSHOT"])
