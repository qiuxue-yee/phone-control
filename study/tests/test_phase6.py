"""Offline cases. All vision requests use injected transports and disposable ledgers."""

import multiprocessing
import queue
import tempfile
import threading
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw


from capture import Laser
from context_pack import Layout
from live import StableFrames, process_frame
from notebook import Notebook, Sheet, clean_panel
from prepared import Prepared
from stream_demo import sheet


class PaperCache(unittest.TestCase):
    def test_jitter_loop(self):
        base = sheet().crop((0, 0, 1040, 720))
        laser = Laser()
        q = queue.Queue()
        stable = StableFrames(q)
        for i in range(12):
            p = base.copy()
            if 2 <= i <= 8:
                pen = ImageDraw.Draw(p)
                pen.ellipse((817, 313, 874, 369), outline="red", width=13)
                pen.ellipse((821, 317, 870, 365), outline="white", width=4)
            p = p.transform(
                p.size, Image.Transform.AFFINE, (1, 0, i % 3 - 1, 0, 1, i % 2), fillcolor="white"
            )
            process_frame(laser, stable, q, p, i * 0.1)
        hits = [box for _, box, _ in q.queue if box]
        self.assertEqual(len(hits), 1)

    def test_overlay(self):
        frame = Image.new("RGB", (1040, 720), "white")
        pen = ImageDraw.Draw(frame)
        pen.rectangle((0, 0, 1040, 100), fill="navy")
        pen.rectangle((950, 107, 1030, 146), fill="black")
        pen.rectangle((20, 676, 60, 695), fill="dimgray")
        pen.line((51, 353, 207, 355), fill="red", width=5)
        view, mask = clean_panel(frame, (0, 101, 1040, 720))
        self.assertEqual(mask.getpixel((980, 25)), 0)
        self.assertEqual(view.getpixel((45, 580)), (255, 255, 255))
        self.assertEqual(view.getpixel((90, 253)), (255, 0, 0))

    def test_blank_and_distant_jump(self):
        book = Notebook()
        full = sheet()
        book.observe(full.crop((0, 0, 1140, 840)))
        book.observe(Image.new("RGB", (1140, 840), "white"))
        book.observe(full.crop((0, 1290, 1140, 2130)))
        self.assertEqual(len(book.sheets), 2)
        for _ in range(4):
            for y in (0, 1290):
                book.observe(full.crop((0, y, 1140, y + 840)))
        self.assertEqual(len(book.sheets), 2)

    def test_edited_sheet_keeps_layout(self):
        stream = Prepared()
        self.addCleanup(stream.close)
        pic = sheet().crop((0, 0, 1140, 900))
        layout = Layout([(82, 31, "1", "", "1. text"), (350, 31, "2", "", "2. text")])
        with patch("prepared.scan", return_value=layout) as read:
            stream.observe(pic)
            stream.jobs[stream.book.current][1].result(3)
            edited = pic.copy()
            ImageDraw.Draw(edited).line((160, 226, 770, 226), fill="green", width=6)
            stream.observe(edited)
            with patch("context_pack.reader", side_effect=AssertionError):
                text, pics, local = stream.select(edited, (970, 184, 1010, 236))
            self.assertFalse(local)
            self.assertIn("1", text)
            self.assertIn((0, 128, 0), set(pics[0].getdata()))
            self.assertEqual(read.call_count, 1)

    def test_tiny_revision(self):
        from prepared import similar

        clean = Image.new("RGB", (1040, 720), "white")
        sign = clean.copy()
        ImageDraw.Draw(sign).rectangle((65, 300, 83, 302), fill="black")
        self.assertFalse(similar(clean, sign))

    def test_timestamps_and_rotation(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        from video_replay import decode

        src = Image.new("RGB", (240, 160), "white")
        src.putpixel((0, 0), (255, 0, 0))
        stamps = (3.0, 3.04, 3.14, 3.14, None, 3.23)
        samples = [SimpleNamespace(time=t, to_image=lambda: src, rotation=90) for t in stamps]
        video = SimpleNamespace(
            streams=SimpleNamespace(video=[SimpleNamespace(average_rate=25)]),
            decode=lambda stream: iter(samples),
        )
        with (
            tempfile.TemporaryDirectory() as root,
            patch("video_replay.av.open", return_value=nullcontext(video)),
        ):
            path = Path(root) / "模拟.mov"
            path.touch()
            frames = list(decode(path))
            self.assertEqual([round(t, 2) for t, _ in frames], [0, 0.04, 0.14, 0.14, 0.18, 0.23])
            self.assertEqual(frames[0][1].size, (160, 240))
            self.assertEqual(frames[0][1].getpixel((0, 239)), (255, 0, 0))

    def test_negative_red_ink(self):
        base = sheet().crop((0, 0, 1040, 720))
        detector = Laser()
        q = queue.Queue()
        for i in range(38):
            page = base.copy()
            if 1 <= i < 32:
                ImageDraw.Draw(page).line((680, 435, 680 + min(14, i) * 13, 435), fill="red", width=6)
            process_frame(detector, None, q, page, i * 0.12)
        self.assertTrue(q.empty())
