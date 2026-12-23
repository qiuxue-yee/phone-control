"""pages.py: from a Goodnotes backup to the problem under a circle; pages kept from one session to the next."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops, ImageDraw

import outline
import pages
from context_pack import Layout, cut, heading, in_sequence
from fixtures import backup, exam
from paper import read, render
from prepared import Prepared

NAME = "Practice Final"


def ipad(page, top=0.0, zoom=1.0, name=NAME, ink=()):
    """The iPad's screen with PAGE on it, TOP points of it scrolled away; INK is drawn on, in points."""
    scale = 1500 / page.rect.width
    view = render(page, scale * zoom)
    pen = ImageDraw.Draw(view)
    for x0, y0, x1, y1 in ink:
        pen.line([v * scale * zoom for v in (x0, y0, x1, y1)], fill="#164586", width=6)
    y = round(top * scale * zoom)
    view = view.crop((0, y, min(view.width, 2300), y + 1470))
    frame = Image.new("RGB", (2360, 1640), (40, 42, 48))
    from PIL import ImageFont
    ImageDraw.Draw(frame).text((700, 60), name, fill="white", font=ImageFont.truetype("arial.ttf", 36))
    frame.paste(view, ((2360 - view.width) // 2, 170))
    return frame, scale * zoom, (2360 - view.width) // 2


class Pages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.dir = Path(temp.name)
        kept = mock.patch.object(outline, "KEPT", cls.dir / "outlines")
        kept.start()
        cls.addClassCleanup(kept.stop)
        cls.pdf = Path(exam(cls.dir / "exam.pdf")).read_bytes()
        cls.drive = cls.dir / "GoodNotes"
        cls.drive.mkdir()
        backup(cls.drive / f"{NAME}.goodnotes", cls.pdf, [{"source": n, "strokes": [[(100, 100), (200, 110)]]} for n in range(1, 6)])
        cls.root = cls.dir / "pages"
        cls.read = pages.refresh(cls.root, [cls.drive])
        cls.doc = read(cls.dir / "exam.pdf")
        cls.addClassCleanup(cls.doc.close)

    def session(self, root=None, **more):
        stream = Prepared(pages.Library(root or self.root), **more)
        self.addCleanup(stream.close)
        return stream

    def circle(self, stream, page, y, x=300, **view):
        frame, scale, left = ipad(self.doc[page - 1], **view)
        stream.observe(frame)
        for _, _, found, *_ in stream.views:
            found.result(timeout=30)                       # how fast this machine is does not matter here
        top = view.get("top", 0)
        cx, cy = left + x * scale, 170 + (y - top) * scale
        return stream.select(frame, (cx - 40, cy - 30, cx + 40, cy + 30))

    def test_backup_becomes_clean_pages(self):
        self.assertEqual(self.read, 1)
        self.assertEqual(pages.refresh(self.root, [self.drive]), 0)               # unchanged: not read again
        folder = self.root / NAME
        self.assertEqual((folder / "original-1.pdf").read_bytes(), self.pdf)      # without the handwriting
        paper = json.loads((folder / "index.json").read_text(encoding="utf-8"))["papers"][0]
        self.assertEqual([p["name"] for p in paper["problems"]], ["1", "2", "3"])
        self.assertEqual([p[0] for p in paper["problems"][1]["parts"]], ["2.1", "2.2", "2.3"])
        self.assertEqual(paper["problems"][1]["refs"], [5])                       # printed page 4
        self.assertEqual(paper["loose"], [5])

    def test_whole_problem_from_the_original(self):
        stream = self.session()
        text, pics, note = self.circle(stream, 3, 420, top=200, zoom=1.4, ink=[(150, 380, 400, 390)])
        self.assertIn("第 2.2 题", text)
        paper, on = stream.circled                                                # kept for the review
        self.assertEqual((paper.name, [p["name"] for p in on["problems"]], on["part"]), (NAME, ["2"], "2.2"))
        self.assertTrue(paper.source.endswith(f"{NAME}.goodnotes"))
        self.assertEqual(note, "")
        self.assertEqual(len(pics), 3)                                            # the problem, the page it refers to, the screen
        self.assertGreater(pics[0].height, 1200)                                  # from its title on, all three parts
        blue = lambda im: ImageChops.subtract(im.split()[2], im.split()[0]).getextrema()[1] > 80
        self.assertEqual([blue(p) for p in pics], [False, False, True])           # the ink of now is on the screen only
        for page, y, want in ((2, 170, "1.1"), (4, 100, "2.3"), (4, 420, "3")):
            with self.subTest(want):
                self.assertIn(f"第 {want} 题", self.circle(stream, page, y)[0])

    def test_between_two_problems_and_on_a_reference_page(self):
        stream = self.session()
        start = next(p["start"][1] for p in next(iter(stream.library.all())).problems if p["name"] == "3")
        text, pics, _ = self.circle(stream, 4, start)
        self.assertIn("第 2、3 题", text)
        text, pics, _ = self.circle(stream, 5, 200)
        self.assertNotIn("第 ", text)
        self.assertEqual(len(pics), 2)

    def test_lecture_notes_have_no_problems(self):
        import pymupdf
        for title, numbered in (("Lecture Notes for 15-000", 1), ("Queues and Stacks", 24)):
            with self.subTest(title), pymupdf.open() as doc:
                for n in range(26):
                    page = doc.new_page()
                    if not n:
                        page.insert_text((72, 60), title, fontsize=16)
                    if n in (1, 1 + numbered):
                        page.insert_text((72, 100), f"{1 if n == 1 else 2}. All about queues", fontsize=12, fontname="hebo")
                    page.insert_text((72, 140), f"the queue on page {n} holds many words", fontsize=10)
                path = self.dir / f"notes-{numbered}.pdf"
                doc.save(path)
                self.assertTrue(outline.of_pdf(path)["problems"])
                self.assertEqual(pages.describe(path)["problems"], [])

    def test_problems_pasted_as_one_picture_are_not_white(self):
        import pymupdf
        with pymupdf.open() as page_as_text, pymupdf.open() as doc:
            page = page_as_text.new_page(width=420, height=300)
            for k, (y, text) in enumerate(((30, "Question 1"), (50, "Show that the first queue is empty."), (70, "Say why it stays empty."),
                                           (160, "Question 2"), (180, "Show that the second queue is full."), (200, "Say why it stays full."))):
                page.insert_text((10, y), text, fontsize=13, fontname="hebo" if k % 3 == 0 else "helv")
            doc.new_page().insert_image((90, 80, 510, 380), stream=page.get_pixmap(dpi=200).tobytes("png"))
            path = self.dir / "pasted.pdf"
            doc.save(path)
        found = pages.describe(path)["problems"]
        self.assertEqual([p["name"] for p in found], ["1", "2"])
        for p in found:
            crop = cut(path, tuple(map(tuple, p["cuts"]))).convert("L")
            self.assertGreater(sum(crop.histogram()[:128]), 500)

    def test_a_title_belongs_to_the_problem_under_it(self):
        import pymupdf
        with pymupdf.open() as doc:
            page = doc.new_page()
            for y, text, font in ((80, "1. Find the end of the queue.", "helv"), (300, "Recitation 16 / Stacks", "hebo"), (318, "Source: week 9", "helv"),
                                  (350, "2. Find the top of the stack.", "helv"), (372, "Explain it.", "helv")):
                page.insert_text((72, y), text, fontsize=11, fontname=font)
            path = self.dir / "titles.pdf"
            doc.save(path)
        one, two = pages.describe(path)["problems"]
        self.assertLess(two["start"][1], 300)
        self.assertLess(one["cuts"][-1][2], 300)

    def test_a_chapter_of_problems_is_cut_into_its_problems(self):
        import pymupdf
        with pymupdf.open() as doc:
            for n in (1, 2):
                page = doc.new_page()
                page.insert_text((72, 60), f"{n}  All about queues", fontsize=16, fontname="hebo")
                if n == 2:
                    page.insert_text((90, 80), "and Their Friends", fontsize=16, fontname="hebo")     # the title goes on
                for k in (1, 2, 3):
                    page.insert_text((72, 180 * k - 60), f"{n}.{k}  Look at the queue below.", fontsize=11, fontname="hebo")
                    for j, part in enumerate("ab"):
                        page.insert_text((90, 180 * k - 30 + 30 * j), f"({part}) Say what it holds.", fontsize=11)
            path = self.dir / "chapters.pdf"
            doc.save(path)
        found = pages.describe(path)["problems"]
        self.assertEqual([p["name"] for p in found], [f"{n}.{k}" for n in (1, 2) for k in (1, 2, 3)])
        self.assertEqual([len(p["cuts"]) for p in found], [1] * 6)
        self.assertTrue(all(a["cuts"][0][2] <= b["cuts"][0][1] + 1 for a, b in zip(found, found[1:]) if a["start"][0] == b["start"][0]))

    def test_nothing_printed_in_sight_names_no_problem(self):
        stream = self.session()
        self.circle(stream, 4, 420)
        blank = Image.new("RGB", (1500, 1470), "white")
        frame = ipad(self.doc[3])[0]
        frame.paste(blank, (430, 170))
        stream.observe(frame)
        text, pics, note = stream.select(frame, (800, 700, 900, 780))
        self.assertIn("没认出是哪一题", text)
        self.assertEqual(len(pics), 2)                                            # the problem looked at before, and the screen
        self.assertTrue(note)

    def test_writing_space_further_down_the_same_page(self):
        stream = self.session()
        ink = [(120 + 7 * k, 500 + 13 * (k * k % 17), 126 + 9 * k, 520 + 11 * (k * 5 % 19)) for k in range(30)]
        self.circle(stream, 4, 420, top=150, zoom=1.4, ink=ink)
        text, pics, _ = self.circle(stream, 4, 620, top=445, zoom=1.4, ink=ink)   # only handwriting in sight
        self.assertIn("第 3 题", text)
        self.assertEqual(len(pics), 2)

    def test_the_same_paper_twice_and_another_one(self):
        root = self.dir / "twice"
        shutil.copytree(self.root, root)
        shutil.copytree(root / NAME, root / "Copy")
        stream = self.session(root)
        self.assertIn("第 2.2 题", self.circle(stream, 3, 420, name="Untitled")[0])
        other = exam(self.dir / "other.pdf", seed=8)
        with read(other) as doc:                                                  # not in any backup
            self.assertIsNone(stream.finder.submit(stream.library.find, render(doc[2], 2), lambda: [(200, "2 Queues (20 points)")]).result())

    def test_damaged_files_and_no_drive(self):
        root = self.dir / "damaged"
        shutil.copytree(self.root, root)
        (root / "Broken").mkdir()
        (root / "Broken" / "index.json").write_text('{"made": 1, "pap', encoding="utf-8")
        (root / NAME / "seen").mkdir()
        (root / NAME / "seen" / "x.json").write_text("{", encoding="utf-8")
        self.assertEqual(len(pages.Library(root).all()), 1)
        self.assertEqual(pages.Seen(root).kept, [])
        self.assertEqual(pages.refresh(root, []), 0)                              # Drive is not there: what is kept stays
        self.assertEqual(len(pages.Library(root).all()), 1)
        (self.drive / "bad.goodnotes").write_bytes(b"no")
        self.addCleanup((self.drive / "bad.goodnotes").unlink)
        with mock.patch("builtins.print") as said:
            self.assertEqual(pages.refresh(root, [self.drive]), 0)
        self.assertIn("bad.goodnotes", said.call_args[0][0])

    def test_stitched_pages_come_back_the_next_day(self):
        root, log = self.dir / "stitched", mock.Mock()
        first = Prepared(None, pages.Seen(root, log))
        for top in (0, 120, 200):
            first.observe(ipad(self.doc[2], top)[0])
        until = time.monotonic() + 40
        while first.jobs and time.monotonic() < until:
            first.collect()
            time.sleep(.05)
        first.close()
        self.assertEqual(len(list(root.glob("*/seen/*.webp"))), 1)
        second = Prepared(None, pages.Seen(root, log))
        self.addCleanup(second.close)
        frame = ipad(self.doc[2], 300, 1.4)[0]                                    # only the lower half, larger: no number in sight
        second.observe(frame)
        until = time.monotonic() + 40
        while time.monotonic() < until and not (second.recalls and all(f is None for _, f in second.recalls.values())):
            second.collect()
            time.sleep(.05)
        text, pics, _ = second.select(frame, (900, 700, 980, 760))
        self.assertIn("第 2.2 题", text)
        self.assertGreater(pics[0].height, 1.2 * 1470 * 1440 / 2100)
        log.assert_not_called()

    def test_a_full_disk_is_said_once_and_study_goes_on(self):
        log = mock.Mock()
        seen = pages.Seen(self.dir / "full", log)
        layout = Layout([(10 * k, 9, "", "", f"some printed words number{k} here") for k in range(9)])
        with mock.patch.object(pages, "put", side_effect=OSError("disk full")):
            for _ in range(2):
                self.assertIsNone(seen.save("x", Image.new("RGB", (400, 400), "white"), layout))
        log.assert_called_once()


class Labels(unittest.TestCase):
    def test_one_line(self):
        for text, want in {"Problem 3. Find": ("3", ""), "2.4 Let": ("2", ".4"), "b) Prove": ("", "b"), "Part (c)": ("", "c"),
                           "3. (a) Let A": ("3", "a"), "B. Write": ("", "b"), "Exercise 12: Show": ("12", ""), "231=91*2+49": ("", ""),
                           "012.3": ("", ""), "Reference: formulas": ("appendix", ""), "10pts Task 1.2 Give": ("1", ".2")}.items():
            with self.subTest(text):
                self.assertEqual(heading(text), want)

    def test_a_number_out_of_line_is_handwriting(self):
        row = lambda y, n, t, p="": (y, 30, n, p, t)
        lines = [row(0, "4", "4. Find the rank."), row(100, "2", "2. x 3"), row(200, "5", "5. Prove that it is."), row(300, "31", "31) = 7")]
        self.assertEqual([x[2] for x in in_sequence(lines)], ["4", "", "5", ""])
        lines = [row(0, "2", "2. Prove by induction that it is."), row(300, "9", "9.3 + 1", ".3")]
        self.assertEqual([x[2] for x in in_sequence(lines)], ["2", ""])            # handwriting has no say
        lines = [row(0, "", "(a) Let", "a"), row(50, "3", "3."), row(99, "", "(b) Let", "b")]
        self.assertEqual([x[2] for x in in_sequence(lines)], ["", "", ""])


if __name__ == "__main__":
    unittest.main()
