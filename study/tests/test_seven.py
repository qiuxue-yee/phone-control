import queue
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from capture import Laser
from delivery import packet
from live import StableFrames, process_frame
from stream_demo import sheet
from video_replay import receiver


class PhaseSeven(unittest.TestCase):
    def test_shift_keeps_exposed_strips(self):
        from live import stabilize

        base = Image.effect_noise((820, 540), 28).convert("RGB")
        for dx, dy in ((2, -1), (-2, 1), (0, -2), (1, 0)):
            current = base.copy()
            current.paste(base, (dx, dy))
            expected = current.copy()
            expected.paste(current, (-dx, -dy))
            self.assertEqual(stabilize(base, current), expected)

    def test_subthreshold_marks_update_baseline(self):
        detector = Laser()
        pic = Image.new("RGB", (200, 150), "white")
        detector.feed_all(pic, 0)
        for i in (1, 2):
            pic = pic.copy()
            pic.paste("red", (20*i, 10, 20*i+5, 14))  # exactly 20 more pixels
            self.assertFalse(detector.feed_all(pic, i/10))
            self.assertEqual(detector.frames, 0)
            self.assertIs(detector.base, pic)
        pic = pic.copy()
        pic.paste("red", (60, 10, 67, 13))
        detector.feed_all(pic, .3)
        self.assertEqual(detector.frames, 1)

    def test_no_idle_gap(self):
        queue_ = queue.Queue()
        stable = StableFrames(queue_)
        pic = Image.new("RGB", (720, 540), "white")
        for i in range(20):
            frame = pic.copy()
            ImageDraw.Draw(frame).line((38, 180, 80 + i, 190), fill="black")
            stable.flush(i * 0.05)
            stable.update(frame, i * 0.05)
        self.assertEqual(queue_.qsize(), 1)
        self.assertLessEqual(queue_.get()[2], 0.5)
        stable.flush(1.5)
        self.assertEqual(queue_.get_nowait()[0], frame)

    def test_sparse_paper_jitter(self):
        from live import stabilize

        pic = Image.new("RGB", (2000, 1300), "white")
        draw = ImageDraw.Draw(pic)
        draw.rectangle((0, 0, 2000, 174), fill="navy")
        for x in range(80, 1960, 83):
            draw.rectangle((x, 69, x + 31, 123), outline="white", width=4)
        draw.line((352, 410, 522, 518), fill="black", width=2)
        shifted = pic.transform(
            pic.size, Image.Transform.AFFINE, (1, 0, -1, 0, 1, 1), fillcolor="white"
        )
        aligned = stabilize(pic, shifted)
        box = (10, 10, 1990, 1290)
        self.assertEqual(pic.crop(box), aligned.crop(box))

    def test_scroll_before_fade(self):
        clean = sheet().crop((0, 0, 1140, 840))
        active = clean.copy()
        pen = ImageDraw.Draw(active)
        pen.ellipse((894, 500, 956, 562), outline="red", width=12)
        pen.ellipse((898, 504, 952, 558), outline="white", width=4)
        q = queue.Queue()
        detector = Laser()
        sampler = StableFrames(q)
        for i, f in enumerate(
            [
                clean,
                active,
                active,
                active,
                active.crop((0, 110, 1140, 950)),
                clean.crop((0, 110, 1140, 950)),
            ]
        ):
            process_frame(detector, sampler, q, f, i * 0.12)
        hits = [x for x in q.queue if x[1]]
        self.assertEqual(len(hits), 1)
        self.assertIsInstance(hits[0][1], tuple)
        self.assertEqual(hits[0][0], clean)
        self.assertEqual(hits[0][-1], 0.6)


    def test_ocr_top_margin(self):
        from context_pack import Layout, section
        from notebook import Sheet

        pic = Image.new("RGB", (640, 900), "white")
        ImageDraw.Draw(pic).rectangle((77, 57, 94, 68), fill="black")
        src = Sheet(
            pic,
            (),
            1,
            Layout([(64, 20, "2", "", "2. Compute"), (720, 20, "3", "", "3. Next")], ocr=True),
        )
        _, clips, _, _ = section([src], src, 370)
        self.assertEqual(clips[0].size, (640, 676))
        self.assertEqual(clips[0].getpixel((80, 14)), (0, 0, 0))

    def test_unseen_reference_beyond_six(self):
        from context_pack import Layout
        from notebook import Sheet
        from prepared import Prepared

        stream = Prepared()
        self.addCleanup(stream.close)

        def paper(n, lines):
            return Sheet(Image.new("RGB", (600, 720), "white"), (), n, Layout(lines, (n, 20)))

        appendix = paper(1, [(90, 20, "appendix", "", "REFERENCE: graph")])
        current = paper(13, [(100, 20, "8", "", "8. Use page 1."), (580, 20, "9", "", "9. Next")])
        stream.book.sheets = [appendix, *[paper(i, []) for i in range(3, 11)], current]
        stream.book.visible = [((0, 0, 600, 720), current, 0, 600)]
        stream.last = current.image
        stream.index()
        text, pics, local = stream.select(current.image, (450, 260, 510, 320))
        self.assertFalse(local)
        self.assertIn("另附", text)
        self.assertTrue(stream.focused)
        self.assertEqual(len(pics), 2)
        self.assertEqual(current.image.getpixel((450, 260)), (255, 255, 255))


if __name__ == "__main__":
    unittest.main()
