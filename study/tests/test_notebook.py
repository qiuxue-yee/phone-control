import queue
import unittest

from PIL import Image, ImageDraw

from context_pack import Layout, images, worksheet_pack
from live import StableFrames
from notebook import Notebook, Sheet
from stream_demo import replay, sheet


def page(n, lines):
    pic = Image.new("RGB", (800, 1000), "white")
    return Sheet(pic, (), n, Layout(lines, (n, 3)))


class Memory(unittest.TestCase):
    def test_settle(self):
        q = queue.Queue()
        buffer = StableFrames(q)
        for i in range(10):
            buffer.update(i, i * 0.1)
            buffer.flush(i * 0.1 + 0.15)
        self.assertTrue(q.empty())
        buffer.flush(1.4)
        buffer.flush(1.6)
        self.assertEqual(q.qsize(), 1)
        self.assertEqual(q.get()[0], 9)

    def test_vertical_cache(self):
        from unittest.mock import patch

        full = sheet()
        book = Notebook()
        book.observe(full.crop((0, 0, 1140, 900)))
        with patch("notebook.features", side_effect=AssertionError("unexpected feature scan")):
            for y in (110, 520, 1000, 1230, 900, 500, 0, 0):
                book.observe(full.crop((0, y, 1140, y + 900)))
                self.assertEqual(book.viewport[1], y)
            self.assertEqual(len(book.sheets), 1)
            self.assertEqual(book.current.image, full)
            self.assertEqual(book.current.cost, 1140 * 2130 * 3)
            edited = full.crop((0, 0, 1140, 900))
            ImageDraw.Draw(edited).line((180, 500, 420, 500), fill="red", width=5)
            book.observe(edited)
            self.assertEqual(book.current.image.getpixel((300, 500)), (255, 0, 0))
            book.observe(full.crop((0, 0, 1140, 900)))
            self.assertEqual(book.current.image, full)

    def test_two_panels(self):
        frame = Image.new("RGB", (1140, 900), "black")
        full = sheet()
        frame.paste(full.crop((0, 400, 1140, 1150)), (0, 0))
        frame.paste(full.crop((0, 0, 1140, 122)), (0, 778))
        book = Notebook()
        for i in range(10):
            frame.putpixel((i, 800), (225, 0, 0))
            book.observe(frame)
        self.assertEqual(len(book.sheets), 2)
        self.assertEqual(book.current.image.height, 122)

    def test_swipe(self):
        q = queue.Queue()
        buf = StableFrames(q)
        im = sheet()
        for i in range(7):
            buf.update(im.crop((0, i * 190, 1140, i * 190 + 900)), i * 0.11)
        buf.flush(1.2)
        self.assertGreaterEqual(q.qsize(), 2)
        book = Notebook()
        while not q.empty():
            book.observe(q.get()[0])
        self.assertEqual(len(book.sheets), 1)
        self.assertEqual(book.current.image.height, 2040)

    def test_unpaged_parts(self):
        a = page(1, [(90, 35, "1", "", "1. matrix"), (320, 34, "", "a", "(a) prove")])
        b = page(2, [(130, 36, "", "b", "(b)"), (547, 40, "", "c", "(c)"), (849, 40, "", "d", "(d)")])
        a.layout.page = b.layout.page = None
        book = Notebook()
        book.sheets = [a, b]
        text, pics, local = worksheet_pack(book, b, 710)
        self.assertTrue(local)
        self.assertIn("没认出题号", text)                  # 1(b) after 1(a)? it could be 2(b): joined, but no number
        self.assertEqual(pics[0].height, 1930)
        alt = page(1, [(80, 35, "3", "", "3."), (180, 34, "", "a", "(a)")])
        alt.layout.page = None
        book.sheets.insert(0, alt)
        text, pics, local = worksheet_pack(book, b, 710)
        self.assertTrue(local)
        self.assertIn("没认出题号", text)
        self.assertEqual(pics[0].height, 1010)

    def test_mark_reconnects_overlapping_caches(self):
        full = sheet()
        book = Notebook()
        # Three initially separate views. The middle view bridges both.
        for y in (0, 1080, 535):
            part = full.crop((0, y, 1140, y + 980))
            if y == 535:
                ImageDraw.Draw(part).rectangle((300, 390, 355, 415), fill="lime")
            from notebook import features

            book.sheets.append(Sheet(part, features(part), y))
        current = book.sheets[-1]
        cy = book.reconnect(current, 411)
        self.assertEqual(len(book.sheets), 1)
        self.assertAlmostEqual(cy, 946, delta=2)
        self.assertAlmostEqual(current.image.height, 2060, delta=2)
        self.assertEqual(current.image.getpixel((330, cy)), (0, 255, 0))

    def test_repeat_heading(self):
        h = "(c) Show the eigenvalues are nonnegative."
        a = page(
            1,
            [
                (90, 35, "1", "", "1. matrix"),
                (120, 35, "", "a", "(a)"),
                (320, 34, "", "b", "(b)"),
                (800, 36, "", "c", h),
            ],
        )
        b = page(2, [(110, 36, "", "c", h), (500, 35, "", "d", "(d)")])
        b.layout.page = None
        book = Notebook()
        book.sheets = [a, b]
        text, pics, local = worksheet_pack(book, b, 270)
        self.assertTrue(local)
        self.assertIn("1(c)", text)
        self.assertEqual(pics[0].height, 1620)
        b.layout.lines[0] = (110, 36, "", "c", "(c) Determine the volume of the box.")
        self.assertIn("没认出题号", worksheet_pack(book, b, 270)[0])

    def test_replay(self):
        book, (text, pics, local) = replay(with_focus=True)
        self.assertEqual(len(book.sheets), 1)
        self.assertEqual(book.current.image.size, (1140, 2130))
        self.assertEqual(len(pics), 2)
        # A blue frame on empty paper must fail the demo regression.
        detail = pics[1]
        import numpy as np
        ys, xs = np.nonzero((np.asarray(detail) == (0x22, 0x7C, 0xB3)).all(axis=2))      # the frame round the spot
        x, y = int(xs.min() + xs.max()) // 2, int(ys.min() + ys.max()) // 2
        ink = detail.crop((x-30, y-30, x+30, y+30))
        self.assertIn((22, 69, 134), set(ink.getdata()))
        self.assertFalse(local)
        self.assertIn("2(c)", text)
        self.assertIn("另附已看过的 Problem 1", text)
        # The overwritten blue line is gone. The green revision is present.
        self.assertIn((23, 100, 66), set(pics[0].crop((0, 430, 900, 550)).getdata()))
        self.assertNotIn((22, 69, 134), set(pics[0].crop((0, 465, 900, 540)).getdata()))
        self.assertGreater(pics[0].height, 1750)
        book.clear()
        self.assertFalse(book.sheets)
        self.assertIsNone(book.current)

    def test_zoom_erase(self):
        book = Notebook()
        original = sheet().crop((0, 0, 1140, 1000))
        book.observe(original)
        sub = original.crop((80, 250, 1040, 940))
        ImageDraw.Draw(sub).rectangle((20, 540, 800, 640), fill="white")
        book.observe(sub.resize((1440, 1035)))
        self.assertEqual(len(book.sheets), 1)
        self.assertEqual(
            book.current.image.crop((120, 820, 710, 873)).convert("L").getextrema(), (255, 255)
        )

    def test_next_page_and_gap(self):
        a = page(1, [(150, 20, "2", "", "2. Compute"), (300, 20, "", "a", "(a) first")])
        b = page(2, [(100, 20, "", "b", "(b) next"), (530, 20, "", "c", "(c) next")])
        c = page(3, [(320, 20, "3", "", "3. other")])
        book = Notebook()
        book.sheets = [a, b, c]
        text, pics, local = worksheet_pack(book, b, 700)
        self.assertIn("2(c)", text)
        self.assertFalse(local)
        self.assertEqual(len(pics), 1)
        self.assertEqual(pics[0].height, 2200)
        book.sheets = [a, c]
        with self.assertRaises(ValueError):
            worksheet_pack(book, c, 200)
        book.sheets = [a, b]
        b.layout = Layout([(100, 20, "", "c", "(c) third")], (2, 3))
        text, _, local = worksheet_pack(book, b, 300)
        self.assertTrue(local)
        self.assertIn("不连续", text)

    def test_numbered_sheets_ocr(self):
        from PIL import ImageFont

        from context_pack import assemble

        book = Notebook()
        full = sheet()
        for i, (start, end) in enumerate([(0, 950), (950, 2130)]):
            part = Image.new("RGB", (1140, end - start + 90), "white")
            part.paste(full.crop((0, start, 1140, end)), (0, 90))
            ImageDraw.Draw(part).text(
                (820, 20), f"Page {i + 1} of 2", font=ImageFont.truetype("times.ttf", 30), fill="black"
            )
            book.observe(part)
        text, pics, local = assemble(book, part, (975, 707, 1060, 790))
        self.assertFalse(local)
        self.assertEqual(len(pics), 1)
        self.assertIn("2(c)", text)
        self.assertIn("Problem 1", text)
        self.assertGreater(pics[0].height, 1850)

    def test_remote_reference_page(self):
        book = Notebook()
        a = page(
            1,
            [
                (100, 25, "2", "", "2. Sort the list"),
                (150, 25, "", "a", "(a) Use page 3."),
                (650, 25, "3", "", "3. Other"),
            ],
        )
        c = page(3, [(100, 25, "appendix", "", "REFERENCE: graph")])
        book.sheets = [a, c]
        text, pics, local = worksheet_pack(book, a, 330)
        self.assertIn("另附已看过的印刷第 3 页", text)
        self.assertFalse(local)
        self.assertEqual(pics[0].height, 1570)
        book.sheets = [a]
        self.assertTrue(worksheet_pack(book, a, 330)[2])

    def test_budget(self):
        book = Notebook(limit=5 * 1024 * 1024)
        page = sheet()
        book.observe(page.crop((0, 0, 1140, 900)))
        book.observe(page.crop((0, 1200, 1140, 2100)))
        self.assertEqual(book.evicted, 1)
        self.assertEqual(len(book.sheets), 1)

    def test_large_pack(self):
        pics = images([Image.new("RGB", (800, 7500), "white")])
        self.assertLessEqual(len(pics), 3)
        self.assertEqual(sum(p.height - 10 for p in pics), 7500)
