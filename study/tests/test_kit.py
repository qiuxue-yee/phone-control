"""study kit (studypdf.py): finding problem starts, checking crops, cropping. Offline; no LaTeX run."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kit"))
import studypdf  # noqa: E402
from studypdf import outline  # noqa: E402


def make_pdf(path: Path, lines: list[tuple[float, str]]) -> None:
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    for y, text in lines:
        page.insert_text((72, y), text, fontsize=11)
    doc.save(path)


class Kit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        kept = mock.patch.object(outline, "KEPT", self.dir / "outlines")     # not the user's own lists
        kept.start()
        self.addCleanup(kept.stop)
        make_pdf(self.dir / "exam.pdf", [(100, "Problem 1. Find the angle."), (120, "(a) between u and v"),
                                         (140, "(b) between u and w"),
                                         (300, "Problem 2. Compute the determinant."),
                                         (320, "Solution: it is 3")])

    def spec(self, items, **extra):
        spec = {"output": "out/book.pdf", "sections": [{"items": items}], **extra}
        path = self.dir / "spec.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return str(path)

    def _write(self, spec):
        path = self.dir / "draft.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return str(path)

    def test_find_lists_problem_starts(self):
        hits = studypdf.find(str(self.dir / "exam.pdf"))
        self.assertEqual([h["text"][:9] for h in hits], ["Problem 1", "(a) betwe", "(b) betwe", "Problem 2"])

    def test_clean_crop_passes(self):
        r = studypdf.check(self.spec([{"label": "Exam P1", "pdf": "exam.pdf", "page": 1, "y": [85, 130]}]))
        self.assertTrue(r["ok"], r)

    def test_nothing_recognised_is_not_a_pass(self):
        r = studypdf.check(self.spec([]))
        self.assertEqual((r["ok"], r["items"]), (False, 0))
        self.assertIn("没有认出任何题", r["problems"][0])
        make_pdf(self.dir / "notes.pdf", [(100, "These are lecture notes about angles.")])
        self.assertIn("没有认出任何题", studypdf.draft(str(self.dir / "notes.pdf"))["sections"][0]["why"][0])

    def test_cut_line_leak_missing_and_duplicate_are_reported(self):
        r = studypdf.check(self.spec(
            [{"label": "Exam P1", "pdf": "exam.pdf", "page": 1, "y": [85, 115]},
             {"label": "Exam P1", "pdf": "exam.pdf", "page": 1, "y": [285, 330]},
             {"label": "Exam P3", "pdf": "nope.pdf", "page": 1}],
            expected=["Exam P1", "Exam P4"]))
        text = "\n".join(r["problems"])
        self.assertFalse(r["ok"])
        self.assertIn("cuts through the line \"(a) between u and v\"", text)
        self.assertIn("answer leaking", text)
        self.assertIn("missing file nope.pdf", text)
        self.assertIn("Exam P1: appears twice", text)
        self.assertIn("expected but not in the book: Exam P4", text)

    def test_draft_splits_problems_into_parts_and_pairs_answers(self):
        make_pdf(self.dir / "ws.pdf", [(100, "Problem 1. Let u = (1, 2)."), (120, "(a) Find |u|."),
                                       (140, "(b) Find the unit vector."), (200, "Problem 2. Compute 2 + 2."),
                                       (400, "10."), (420, "Problem 3. Prove it.")])
        make_pdf(self.dir / "sol.pdf", [(100, "Problem 1. |u| = 5^(1/2)"), (300, "Problem 3. Done.")])
        spec = studypdf.draft(str(self.dir / "ws.pdf"), str(self.dir / "sol.pdf"), "WS")
        items = spec["sections"][0]["items"]
        self.assertEqual([i["label"] for i in items], ["WS Q1", "WS Q2", "WS Q3"])   # "10." is not a problem
        self.assertEqual(len(items[0]["subs"]), 2)                    # stem + (a), then (b)
        self.assertEqual(items[1]["answer"], "missing")
        self.assertEqual(items[2]["answer"]["parts"][0]["page"], 1)
        y0, y1 = items[0]["subs"][0]["parts"][0]["y"]
        self.assertTrue(y0 < 92 and 125 < y1 < 132)                  # cut in the gap above (b), not through it

    def test_answers_that_count_from_one_again_go_by_their_order(self):
        """Six old exam problems numbered through; the answers are two exams, each beginning at 1."""
        parts = {1: "ab", 2: "", 3: "abc", 4: "", 5: "ab", 6: ""}

        def paper(name, numbers):
            doc = fitz.open()
            for k, n in enumerate(numbers, 1):
                page = doc.new_page(width=612, height=792)
                page.insert_text((72, 100), f"{n}. (25 points) Show that f number {k} is continuous.", fontsize=11)
                for j, part in enumerate(parts[k]):
                    page.insert_text((90, 140 + 60 * j), f"({part}) Find x.", fontsize=11)
            doc.save(self.dir / name)
            return str(self.dir / name)
        made = studypdf.draft(paper("old.pdf", [1, 2, 3, 4, 5, 6]), paper("old-sol.pdf", [1, 2, 3, 1, 2, 3]), "Old")["sections"][0]
        self.assertEqual([i["answer"]["parts"][0]["page"] for i in made["items"]], [1, 2, 3, 4, 5, 6])
        self.assertIn("先后顺序", " ".join(made["why"]))
        parts[5] = parts[1] = ""                                                  # other problems: not by their order
        made = studypdf.draft(str(self.dir / "old.pdf"), paper("other-sol.pdf", [1, 2, 3, 1, 2, 3]), "Old")["sections"][0]
        self.assertEqual(made["items"][5]["answer"], "missing")

    def test_answers_released_later_are_found_in_the_course_folder(self):
        course = self.dir / "21-000"
        for folder in ("Fall 2026/Homework", "Fall 2026/Solutions", "Fall 2025/Solutions"):
            (course / folder).mkdir(parents=True)
        (course / "course.md").write_text("", encoding="utf-8")
        make_pdf(course / "Fall 2026/Homework/HW 01.pdf", [(100, "1. Find x."), (200, "2. Find y."), (300, "3. Find z.")])
        spec = studypdf.draft(str(course / "Fall 2026/Homework/HW 01.pdf"))
        for item in spec["sections"][0]["items"]:
            item["answer"] = "missing"
        path = self._write({**spec, "answers": "out/a.pdf"})
        self.assertEqual(studypdf.check(path)["answers_now"], [])
        make_pdf(course / "Fall 2025/Solutions/HW 1 Solutions.pdf", [(100, "1. Last year."), (200, "2. Last year.")])
        make_pdf(course / "Fall 2026/Solutions/HW 01 - Solutions.pdf", [(100, "1. x = 1."), (200, "2. y = 2.")])
        make_pdf(course / "Fall 2026/Solutions/HW 11 - Solutions.pdf", [(100, "1. No."), (200, "2. No.")])
        r = studypdf.check(path)
        self.assertEqual([a["label"] for a in r["answers_now"]], ["HW 01 Q1", "HW 01 Q2"])       # 3 is still missing
        self.assertTrue(all(a["answer"]["pdf"].endswith("HW 01 - Solutions.pdf") for a in r["answers_now"]), r)
        self.assertTrue(r["ok"], r)                                         # news, not a fault

    def _numbers(self, name, lines, pages=1):
        doc = fitz.open()
        for _ in range(pages):
            page = doc.new_page(width=612, height=792)
            for x, y, text, size in lines:
                page.insert_text((x, y), text, fontsize=size)
        doc.save(self.dir / name)
        items = studypdf.draft(str(self.dir / name), label="T")["sections"][0]["items"]
        return [(i["label"], len(i["subs"])) for i in items]

    def test_other_numbering_styles(self):
        # "1." set apart from "(a)" and a little higher; a lone "2." with its (a) on the next line
        got = self._numbers("styles.pdf", [(50, 104, "1.", 13), (70, 100, "(a) Find the gcd of 6 and 4.", 11),
                                           (70, 140, "(b) Find the lcm.", 11),
                                           (50, 260, "2.", 13), (70, 280, "(a) Let x be odd.", 11),
                                           (70, 320, "(b) Show x^2 is odd.", 11)])
        self.assertEqual(got, [("T Q1", 2), ("T Q2", 2)])
        got = self._numbers("round.pdf", [(50, 100, "(1) Prove the claim for every n.", 11),
                                          (50, 200, "(2) Prove the converse.", 11)])
        self.assertEqual(got, [("T Q1", 1), ("T Q2", 1)])

    def test_score_table_numbered_parts_and_word_parts(self):
        # the cover's score table is not a problem; "Problem N" with (1)(2) or (i)(ii); "Question N" with "Part (a)"
        got = self._numbers("table.pdf", [(50, 60, "Problem 1   20", 11), (50, 76, "Problem 2   30", 11),
                                          (50, 120, "Problem 1 (20 points)", 11),
                                          (70, 150, "(1) State Bayes' theorem.", 11),
                                          (70, 190, "(2) State Fermat's little theorem.", 11),
                                          (50, 260, "Problem 2 (30 points)", 11),
                                          (70, 290, "(i) Show the set is countable.", 11),
                                          (70, 330, "(ii) Show its square is countable.", 11)])
        self.assertEqual(got, [("T Q1", 2), ("T Q2", 2)])
        got = self._numbers("words.pdf", [(50, 100, "Question 1", 11), (70, 130, "Part (a) Find the kernel.", 11),
                                          (70, 170, "Part (b) Find the image.", 11), (50, 300, "Question 2", 11),
                                          (70, 330, "Part (a) Find the rank.", 11), (70, 370, "Part (b) Prove it.", 11)])
        self.assertEqual(got, [("T Q1", 2), ("T Q2", 2)])

    def test_a_problem_that_was_missed_is_reported(self):
        make_pdf(self.dir / "gap.pdf", [(100, "1. Find the rank of A."), (200, "2. Find its kernel."), (300, "4. Prove it.")])
        spec = studypdf.draft(str(self.dir / "gap.pdf"), label="T")
        r = studypdf.check(self._write(spec))
        self.assertTrue([p for p in r["problems"] if "从 2 跳到 4" in p], r)

    def test_a_list_corrected_by_hand_is_used(self):
        pdf = self.dir / "ws.pdf"
        make_pdf(pdf, [(100, "1. Find the rank of A."), (200, "2. Find its kernel."), (300, "Last, prove that both are subspaces.")])
        kept = Path(outline.kept_at(pdf))
        self.assertEqual(len(studypdf.draft(str(pdf))["sections"][0]["items"]), 2)
        found = json.loads(kept.read_text(encoding="utf-8"))
        found["problems"].append({"q": "Last", "points": None, "start": [1, 290], "parts": []})
        kept.write_text(json.dumps(found), encoding="utf-8")
        items = studypdf.draft(str(pdf), label="T")["sections"][0]["items"]
        self.assertEqual([i["label"] for i in items], ["T Q1", "T Q2", "T Last"])
        self.assertLess(items[1]["subs"][-1]["parts"][-1]["y"][1], 292)

    def test_unnumbered_warm_up_and_page_marks(self):
        got = self._numbers("warm.pdf", [(50, 100, "Warm-Up. Name the theorem you would use.", 11),
                                         (70, 125, "(a) Find 7^100 mod 30.", 11), (70, 165, "(b) Solve 18x = 12 mod 28.", 11),
                                         (50, 240, "1. Prove that 7 divides 8^n - 1.", 11),
                                         (290, 770, "Page 1 of 2", 9), (50, 60, "21-127 Worksheet", 9)], pages=1)
        self.assertEqual(got, [("T Warm-Up", 2), ("T Q1", 1)])
        spec = studypdf.draft(str(self.dir / "warm.pdf"))
        last = spec["sections"][0]["items"][-1]["subs"][-1]["parts"][-1]["y"][1]
        self.assertLess(last, 700)                                    # "Page 1 of 2" is not part of the problem

    def test_what_lies_between_two_problems_goes_to_neither_or_the_right_one(self):
        """Seen in real papers: the bar of the next problem's root left under the one above, a rule across the page
        between two problems, a page number under the last line, a scratch page."""
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        put = lambda y, t, p=page: p.insert_text((72, y), t, fontsize=11)
        for y, t in ((100, "1. (5 points) Find the sum."), (300, "2. (5 points) Let x be the root of 7."),
                     (320, "(a) Is it rational?"), (752, "Explain your answer in words.")):
            put(y, t)
        page.draw_line((200, 288), (240, 288), width=.6)                   # the root's bar, just over problem 2
        page.insert_text((300, 768), "1", fontsize=11)
        second = doc.new_page(width=612, height=792)
        put(100, "(b) Is it positive?", second)
        put(300, "3. (5 points) Prove it.", second)
        second.draw_line((72, 280), (540, 280), width=.8)                  # a rule across the page
        put(100, "Scratch Paper", doc.new_page(width=612, height=792))
        doc.save(self.dir / "cuts.pdf")
        one, two, three = studypdf.segments(self.dir / "cuts.pdf")
        self.assertLess(one["subs"][0][-1][2], 288)                        # the bar went down with its root
        self.assertLess(one["subs"][0][-1][2], two["subs"][0][0][1] + 1)
        self.assertLess(two["subs"][0][-1][2], 761)                        # not the page number
        self.assertLess(two["subs"][1][-1][2], 280)                        # not the rule
        self.assertGreater(three["subs"][0][0][1], 280)
        self.assertEqual({pg for sub in three["subs"] for pg, *_ in sub}, {2})     # not the scratch page

    def test_a_crop_taller_than_a_page_is_placed_in_pieces(self):
        make_pdf(self.dir / "tall.pdf", [(40 + 20 * k, f"line {k}") for k in range(37)])
        parts = [{"page": 1, "y": [30, 780]}]
        got = [p["y"] for piece in studypdf.split_tall(self.dir / "tall.pdf", parts, 400) for p in piece]
        self.assertTrue(all(b - a <= 400 for a, b in got), got)
        self.assertEqual((got[0][0], got[-1][1]), (30, 780))
        self.assertTrue(all(got[k][1] == got[k + 1][0] for k in range(len(got) - 1)))      # nothing lost

    def test_an_answer_runs_over_the_pages_but_never_ends_one_on_solution(self):
        make_pdf(self.dir / "long.pdf", [(80, "1. Find x."), (110, "Solution:")] + [(140 + 20 * k, f"step {k}") for k in range(20)])
        parts = [{"page": 1, "y": [66, 560]}]
        got = [p for piece in studypdf.flow(self.dir / "long.pdf", parts) for p in piece]
        self.assertGreater(len(got), 4)
        self.assertEqual((got[0]["y"][0], got[-1]["y"][1]), (66, 560))
        self.assertTrue(all(a["y"][1] == b["y"][0] for a, b in zip(got, got[1:])))        # nothing lost
        self.assertFalse([p for p in got if 100 < p["y"][1] < 128])                       # "Solution:" keeps its first step
        self.assertEqual(len({tuple(p["x"]) for p in got}), 1)                            # one left edge

    def test_the_last_answer_goes_on_over_the_page(self):
        """HW 03 of 21-259: the last solution fills most of another page, and was lost without a word."""
        doc = fitz.open()
        one = doc.new_page(width=612, height=792)
        for y, t in ((100, "1. Find the length."), (300, "Solution: 7."), (640, "2. Find the acceleration"), (700, "r = (t, 1)")):
            one.insert_text((72, y), t, fontsize=11)
        two = doc.new_page(width=612, height=792)
        for k in range(15):
            two.insert_text((72, 90 + 24 * k), f"at the point {k} we get {k}", fontsize=11)
        doc.save(self.dir / "over.pdf")
        parts = studypdf.draft(str(self.dir / "over.pdf"), str(self.dir / "over.pdf"))["sections"][0]["items"][1]["answer"]["parts"]
        self.assertEqual([p["page"] for p in parts], [1, 2])
        self.assertGreater(parts[1]["y"][1], 425)

    def test_a_crop_starts_at_its_first_line_and_stops_short_of_the_next(self):
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "(a) Find A.", fontsize=11)
        page.draw_line((72, 120.5), (200, 120.5), width=.5)               # the top of the next part's matrix
        doc.save(self.dir / "near.pdf")
        y0, y1 = studypdf.snug(self.dir / "near.pdf", [{"page": 1, "y": [60, 120.2]}])[0]["y"]
        self.assertTrue(88 < y0 < 93 and 103 < y1 < 118, (y0, y1))

    def test_a_book_names_each_problem_once_and_keeps_the_parts_in_line(self):
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        for x, y, t in ((72, 100, "1. Let u = (1, 2)."), (92, 130, "(a) Find it."), (92, 170, "(b) Find the other.")):
            page.insert_text((x, y), t, fontsize=11)
        doc.save(self.dir / "ws.pdf")
        spec = studypdf.draft(str(self.dir / "ws.pdf"), str(self.dir / "ws.pdf"), "WS")
        spec["sections"][0]["items"][0]["must"] = True
        tex, out = studypdf.write_book(spec, self.dir, False)
        text = tex.read_text(encoding="utf-8")
        self.assertEqual((text.count("{WS Q1}"), text.count(r"\CropItem["), text.count(r"\CropSub{")), (1, 1, 1))
        self.assertIn("1 problem, 1 starred", text)
        shift = [float(l.rsplit("{", 1)[1][:-1]) for l in text.splitlines() if l.startswith(r"\Crop")]
        self.assertGreater(shift[1] - shift[0], 15)                    # (b) stays 20 pt to the right of "1."
        answers = studypdf.write_book(spec, self.dir, True)[0].read_text(encoding="utf-8")
        self.assertIn(r"\AnswerBook", answers)
        self.assertNotIn("starred", answers)

    def test_scanned_page_is_read_by_ocr(self):
        make_pdf(self.dir / "clean.pdf", [(100, "Problem 1. Compute the determinant of A."), (130, "(a) by cofactors"),
                                          (300, "Problem 2. Find the inverse of A.")])
        pix = fitz.open(self.dir / "clean.pdf")[0].get_pixmap(dpi=150)
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
        doc.save(self.dir / "scan.pdf")
        items = studypdf.draft(str(self.dir / "scan.pdf"))["sections"][0]["items"]
        self.assertEqual([i["label"].split()[-1] for i in items], ["Q1", "Q2"])
        crop = self.dir / "scan-crop.pdf"
        studypdf.crop_to_pdf(self.dir / "scan.pdf", items[0]["subs"][0]["parts"], crop)
        self.assertTrue(fitz.open(crop)[0].get_images())             # the scan is cleaned into a picture

    def test_a_scan_with_hardly_any_ink_stays_white(self):
        import io

        import numpy as np
        from PIL import Image
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.draw_line((100, 100), (120, 100), width=1)
        page.insert_text((100, 300), "3. Prove it.", fontsize=9)
        for clip in (fitz.Rect(0, 0, 612, 792), fitz.Rect(0, 400, 612, 792)):
            with Image.open(io.BytesIO(studypdf.clean_scan(page, clip))) as im:
                self.assertGreater(np.asarray(im).mean(), 240)

    def test_pen_beside_the_print_of_a_scan_is_kept_and_dark(self):
        """Answers written in blue around a printed page, saved as a picture of the page and one of its print."""
        import io

        import numpy as np
        from PIL import Image
        inked = fitz.open()
        page = inked.new_page(width=612, height=792)
        page.insert_text((150, 100), "1. Find a basis for the null space.", fontsize=11)
        page.insert_text((40, 140), "[A:0]", fontsize=14, color=(.3, .4, .8))
        page.insert_text((540, 140), "Basis", fontsize=14, color=(.3, .4, .8))
        print_only = page.get_pixmap(dpi=150, clip=fitz.Rect(140, 80, 400, 200))
        doc = fitz.open()
        scan = doc.new_page(width=612, height=792)
        scan.insert_image(scan.rect, stream=page.get_pixmap(dpi=150).tobytes("png"))
        scan.insert_image(fitz.Rect(140, 80, 400, 200), stream=print_only.tobytes("png"))
        box = studypdf.rect(scan, {"page": 1, "y": [80, 200]})
        self.assertLess(box.x0, 41)
        self.assertGreater(box.x1, 565)
        with Image.open(io.BytesIO(studypdf.clean_scan(scan, fitz.Rect(530, 120, 600, 150)))) as im:
            self.assertLess(np.asarray(im).min(), 30)

    def test_the_last_line_of_a_hand_is_not_cut_off(self):
        """OCR reads no line there; the page number alone is no reason to go further down."""
        ends = []
        for drawn in (False, True):
            page = fitz.open().new_page(width=612, height=792)
            page.insert_text((72, 100), "Problem 1. Compute the determinant of A.", fontsize=11)
            page.insert_text((303, 760), "3", fontsize=11)
            if drawn:
                page.draw_bezier((100, 130), (130, 70), (160, 190), (190, 130), width=1.5)
            doc = fitz.open()
            scan = doc.new_page(width=612, height=792)
            scan.insert_image(scan.rect, stream=page.get_pixmap(dpi=150).tobytes("png"))
            doc.save(self.dir / f"hand{drawn}.pdf")
            ends.append(studypdf.segments(self.dir / f"hand{drawn}.pdf")[0]["subs"][-1][-1][2])
        self.assertLess(ends[0], 110)
        self.assertGreater(ends[1], 145)
        self.assertLess(ends[1], 200)

    def test_a_part_that_opens_a_page_under_a_matrix_is_a_part(self):
        """"(b) ... the vector u = [3 1 2 1]": the vector's first row is the first thing on the page, over "(b)"."""
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 600), "1. Let S be a set of vectors in space.", fontsize=11)
        page.insert_text((90, 640), "(a) Apply the process to the set.", fontsize=11)
        page = doc.new_page(width=612, height=792)
        for y, n in ((70, "3"), (82, "1"), (94, "2"), (106, "1")):
            page.insert_text((400, y), n, fontsize=11)
        page.insert_text((90, 91), "(b) Find a decomposition of the vector u =", fontsize=11)
        page.insert_text((90, 140), "into two orthogonal vectors.", fontsize=11)
        page.insert_text((72, 300), "2. Find the inverse of the matrix.", fontsize=11)
        doc.save(self.dir / "over.pdf")
        subs = studypdf.segments(self.dir / "over.pdf")[0]["subs"]
        self.assertEqual([[pg for pg, _, _ in s] for s in subs], [[1], [2]])
        self.assertLess(subs[1][0][1], 60)                                         # with the top of its vector

    def test_figure_across_the_cut_goes_wholly_to_one_problem(self):
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Problem 1. A ladder against a wall.", fontsize=11)
        page.insert_text((72, 160), "Problem 2. Compute 2 + 2.", fontsize=11)
        page.draw_line((480, 80), (480, 165))                         # the wall: mostly beside Problem 1
        page.draw_line((470, 150), (520, 150))
        doc.save(self.dir / "fig.pdf")
        page = fitz.open(self.dir / "fig.pdf")[0]
        mine, whites = studypdf.tidy(page, studypdf.rect(page, {"page": 1, "y": [80, 145]}))
        self.assertGreater(mine.y1, 165)                              # grown to take the whole figure in
        self.assertTrue(any(w.y0 < 155 and w.x0 < 80 for w in whites))   # Problem 2's text there is whited out
        theirs, whites = studypdf.tidy(page, studypdf.rect(page, {"page": 1, "y": [145, 200]}))
        self.assertEqual(theirs.y0, 145)
        self.assertTrue(any(w.x0 < 481 < w.x1 for w in whites))      # the wall's stray end is whited out

    def test_figure_below_the_text_and_section_titles(self):
        # "the figure below" is kept with its problem; "Recitation Problems" goes to neither neighbour
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "1. The figure below shows a triangle. Find its area.", fontsize=11)
        page.draw_polyline([(200, 120), (300, 120), (250, 200), (200, 120)])
        page.insert_text((72, 260), "Recitation Problems", fontsize=12)
        page.insert_text((72, 290), "2. Prove that 7 is prime.", fontsize=11)
        page.insert_text((72, 330), "3. Prove that 9 is not prime.", fontsize=11)
        doc.save(self.dir / "below.pdf")
        items = studypdf.draft(str(self.dir / "below.pdf"), label="T")["sections"][0]["items"]
        first, second = items[0]["subs"][0]["parts"][0]["y"], items[1]["subs"][0]["parts"][0]["y"]
        self.assertGreater(first[1], 200)                             # the whole triangle
        self.assertLess(first[1], 248)                                # but not the section title
        self.assertGreater(second[0], 262)

    def test_crop_trims_side_margins_and_stacks_parts(self):
        out = self.dir / "crop.pdf"
        width = studypdf.crop_to_pdf(self.dir / "exam.pdf", [{"page": 1, "y": [85, 130]}, {"page": 1, "y": [285, 310]}], out)
        self.assertLess(width[1] - width[0], 400)
        with fitz.open(out) as doc:
            self.assertEqual(doc.page_count, 1)
            self.assertAlmostEqual(doc[0].rect.height, 70, delta=1)
            self.assertIn("Problem 2", doc[0].get_text())


if __name__ == "__main__":
    unittest.main()
