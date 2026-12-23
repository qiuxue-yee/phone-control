"""goodnotes.py: a made-up backup read back; what cannot be read completely must stop, never lose handwriting."""
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

import numpy as np
import pymupdf as fitz

import goodnotes
from fixtures import backup
from graded.prepare import select


def paper(*pages):
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page(width=612, height=792)
        for y, text in lines:
            page.insert_text((72, y), text, fontsize=11)
    return doc.tobytes()


def dark(page, box):
    pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY, clip=fitz.Rect(box))
    return int((np.frombuffer(pix.samples, np.uint8) < 170).sum())


class Goodnotes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.file = self.dir / "Mock 1.goodnotes"
        red = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
        red.set_rect(red.irect, (200, 0, 0))
        self.pictures = {"PIC-1": red.tobytes("png")}
        self.pdf = paper([(100, "1. Find x.")], [(100, "2. Find y.")])
        self.pages = [{"source": 2, "strokes": [[(100, 200), (300, 200)], [(100, 300), (200, 350), (300, 300)]],
                       "erased": [[(100, 500), (300, 500)]], "picture": (400, 600, 100, 50, "PIC-1")},
                      {"strokes": [[(50, 60), (80, 90)]]},
                      {"source": 1}]
        backup(self.file, self.pdf, self.pages, self.pictures)

    def test_pages_strokes_and_pictures(self):
        book = goodnotes.read(self.file)
        self.assertEqual([(p.number, p.source, len(p.strokes), len(p.pictures)) for p in book.pages],
                         [(1, 2, 2, 1), (2, None, 1, 0), (3, 1, 0, 0)])
        self.assertEqual(book.unknown, {})
        first = book.pages[0].strokes[0]
        self.assertEqual((first.points[0], first.points[-1]), ((100, 200), (300, 200)))
        self.assertEqual(list(book.originals().values()), [self.pdf])         # clean: without the handwriting
        book.compose(self.dir / "out.pdf")
        with fitz.open(self.dir / "out.pdf") as doc:
            self.assertIn("2. Find y.", doc[0].get_text())
            self.assertGreater(dark(doc[0], (100, 195, 300, 205)), 150)
            self.assertGreater(dark(doc[0], (100, 295, 300, 330)), 150)
            self.assertEqual(dark(doc[0], (90, 480, 310, 520)), 0)            # erased
            self.assertGreater(dark(doc[0], (405, 605, 495, 645)), 3000)      # the picture
            self.assertGreater(dark(doc[1], (45, 55, 85, 95)), 20)            # blank paper
            self.assertIn("1. Find x.", doc[2].get_text())

    def test_what_cannot_be_read_completely_stops(self):
        cases = {"对不上": lambda f: backup(f, self.pdf, self.pages, self.pictures, stray=True),
                 "图片不在": lambda f: backup(f, self.pdf, self.pages, {"PIC-2": b"x"}),
                 "读不了": lambda f: f.write_bytes(b"not a zip")}
        for words, make in cases.items():
            file = self.dir / "broken.goodnotes"
            make(file)
            with self.subTest(words), self.assertRaisesRegex(goodnotes.Unreadable, words):
                goodnotes.read(file)
        whole = zipfile.ZipFile(self.file)
        with whole, zipfile.ZipFile(self.dir / "cut.goodnotes", "w") as z:
            for name in whole.namelist():
                data = whole.read(name)
                z.writestr(name, data[:-9] if name.startswith("notes/") else data)
        with self.assertRaises(goodnotes.Unreadable):
            goodnotes.read(self.dir / "cut.goodnotes")

    def test_an_unknown_object_is_counted(self):
        from fixtures import _delimited, _pb
        whole = zipfile.ZipFile(self.file)
        with whole, zipfile.ZipFile(self.dir / "new.goodnotes", "w") as z:
            for name in whole.namelist():
                more = _delimited(_pb((1, "t")), _pb((7, [(99, "a text box")]))) if name.startswith("notes/") else b""
                z.writestr(name, whole.read(name) + more)
        self.assertEqual(goodnotes.read(self.dir / "new.goodnotes").unknown, {1: 1, 2: 1})

    def test_found_by_name(self):
        for name in ("21-241/Exam 2 Mock", "21-241/Exam 2 Mock B", "15-122/exam2_mock"):
            f = self.dir / "GoodNotes" / f"{name}.goodnotes"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"")
        where = [self.dir / "GoodNotes"]
        names = lambda text: sorted(f.stem for f in goodnotes.find(text, where))
        self.assertEqual(names("exam 2 mock"), ["Exam 2 Mock", "exam2_mock"])     # the same name twice: the user chooses
        self.assertEqual(names("Mock B"), ["Exam 2 Mock B"])
        self.assertEqual(names("final"), [])
        with unittest.mock.patch.object(goodnotes, "folders", return_value=where):
            self.assertEqual(select("mock b").stem, "Exam 2 Mock B")
            with self.assertRaisesRegex(ValueError, "(?s)有多份.*Exam 2 Mock.goodnotes.*exam2_mock.goodnotes|有多份"):
                select("Exam 2 Mock")
            with self.assertRaisesRegex(ValueError, "找不到"):
                select("no such notebook")


if __name__ == "__main__":
    unittest.main()
