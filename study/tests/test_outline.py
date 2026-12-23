"""outline.py: which problems and parts a paper has. Small PDFs made here; no course files."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import outline  # noqa: E402


class Outline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        keep = mock.patch.object(outline, "KEPT", self.dir / "kept")
        keep.start()
        self.addCleanup(keep.stop)

    def pdf(self, *pages):
        """Pages of lines: "text" at x = 72, or (x, text), or (x, text, font). 24 pt apart, from y = 120."""
        doc = fitz.open()
        for lines in pages:
            page = doc.new_page(width=612, height=792)
            for k, line in enumerate(lines):
                x, text, font = (line if isinstance(line, tuple) else (72, line)) + ("helv",) * (
                    3 - len(line) if isinstance(line, tuple) else 1)
                page.insert_text((x, 120 + 24 * k), text, fontsize=11, fontname=font)
        path = self.dir / f"{len(list(self.dir.glob('*.pdf')))}.pdf"
        doc.save(path)
        return path

    def read(self, *pages):
        return outline.of_pdf(self.pdf(*pages))

    def shape(self, found):
        return {p.get("section", "") + p["q"]: "".join(x["q"] + " " for x in p["parts"]).split()
                for p in found["problems"]}

    def test_every_way_to_write_a_label(self):
        styles = {
            "Problem {}. Find the limit.": "(a) Find x.|(b) Find y.",
            "Question {}: find the limit.": "Part (a) Find x.|Part (b) Find y.",
            "Exercise {} (10 points)": "a) Find x.|b) Find y.",
            "Checkpoint {}": "a. Find x.|b. Find y.",
            "{}. Find the limit.": "(i) Find x.|(ii) Find y.",
            "{}) Find the limit.": "(a) Find x.|(b) Find y.",
            "({}) Find the limit.": "(a) Find x.|(b) Find y.",
            "{}. Find a limit.": "(A) Find x.|(B) Find y.",
            "10pts Task {}. Find the limit.": "(a) Find x.|(b) Find y.",
            "[4 Pts] {}. Find the limit.": "(a) Find x.|(b) Find y.",
        }
        for top, parts in styles.items():
            with self.subTest(top):
                lines = []
                for n in "123":
                    lines += [top.format(n), "Here f is a function on the reals.",
                              *((90, p) for p in parts.split("|")), "Show all steps."]
                found = self.read(lines)
                self.assertEqual([p["q"] for p in found["problems"]], ["1", "2", "3"])
                self.assertEqual({len(p["parts"]) for p in found["problems"]}, {2})
                self.assertEqual(found["why"] + [w for p in found["problems"] for w in p["why"]], [])

    def test_numbers_in_two_steps_and_two_kinds_of_problems(self):
        text = "Here f is a function on the reals."
        ids = lambda found: [p["q"] for p in found["problems"]]
        self.assertEqual(ids(self.read([x for n in ("I.1", "I.2", "II.1", "II.2") for x in (f"Problem {n}. (5 pts) Find it.", text)])),
                         ["I.1", "I.2", "II.1", "II.2"])
        self.assertEqual(ids(self.read([x for n in "123" for x in (f"Problem 5-{n}. [10 points] Find it.", text)])),
                         ["5-1", "5-2", "5-3"])
        found = self.read([x for n in ("Exercise 8.1", "Exercise 8.2", "Problem 8.1", "Problem 8.2") for x in (f"{n}: Find it.", text)])
        self.assertEqual(list(self.shape(found)), ["Exercise8.1", "Exercise8.2", "Problem8.1", "Problem8.2"])
        found = self.read(["Problem 1 - 35%", text, "(1A) Find x.", "(1B) Find y.", "Problem 2 - 65%", text, "(2A) Find x.", "(2B) Find y."])
        self.assertEqual(self.shape(found), {"1": ["A", "B"], "2": ["A", "B"]})
        self.assertIsNone(outline.label("3-4 days later"))
        found = self.read(["1. Find the sum.", text, "2. Find the limit.", text], ["SCRATCH PAPER 1. DO NOT REMOVE FROM THE EXAM.", text],
                          ["SCRATCH PAPER 2. DO NOT REMOVE FROM THE EXAM.", text])
        self.assertEqual((self.shape(found), found["problems"][1]["end"][0]), ({"1": [], "2": []}, 1))

    def test_a_collection_numbered_over_the_numbers_of_its_sources(self):
        def page(n, own, sign, source, theirs):            # "77 ○            Rec 2 Q3" over "3. Let ..."
            head = outline.Line(n, 60, 72, 57, 540, f"{own} {sign} {source}", True, 12.0, pieces=[(57, f"{own} {sign}".strip()), (500, source)])
            return [head, outline.Line(n, 90, 102, 62, 500, f"{theirs}. Let V be a vector space.", False, 12.0),
                    outline.Line(n, 110, 122, 82, 500, "(a) Find a basis of it.", False, 12.0),
                    outline.Line(n, 300, 312, 82, 500, "(b) Find its dimension.", False, 12.0)]
        signs = ["", "★", "○", "≈15", "★ ≈9", "○", "", "★"]
        for first in (1, 76):
            with self.subTest(first):
                per = {k + 1: page(k + 1, first + k, sign, f"review{k // 4 + 1} #{k % 4 + 1}", k % 4 + 1) for k, sign in enumerate(signs)}
                heights = dict.fromkeys(per, 792.0)
                found = outline.outline(outline.body(per, heights), heights)
                self.assertEqual(self.shape(found), {str(first + k): ["a", "b"] for k in range(8)})
                self.assertEqual(len(found["why"]), first > 1)                     # said: the ones before 76 may be missing

    def test_codes_of_the_courses_own_and_a_heading_that_is_nobodys(self):
        bold = lambda text: (72, text, "hebo")
        rules = [f"{n}. {t}" for n, t in enumerate(("Write your name on every page.", "No calculators.", "Good luck!"), 1)]
        body = ["def f(n):", "return the value of n", "Show what it prints."]
        found = self.read(["Quiz 2 instructions", *rules], [bold("CT1:"), *body, bold("CT2:"), *body],
                          [bold("Free Response / FR1: isPrime [15 pts]"), *body], [bold("Free Response / FR2: isSwap [35 pts]"), *body])
        self.assertEqual(list(self.shape(found)), ["CT1", "CT2", "FR1", "FR2"])
        self.assertEqual([p["points"] for p in found["problems"]], [None, None, 15, 35])
        line = lambda page, top, text, heavy: outline.Line(page, top, top + 12, 72, 300, text, heavy, 12.0 if heavy is not None else None)
        per = {n: [line(n, 72, f"CT{n}:", None if n == 3 else True), *(line(n, 100 + 20 * k, t, None if n == 3 else False)
                   for k, t in enumerate(body))] for n in range(1, 5)}               # page 3 is a picture: nobody knows what is bold
        self.assertEqual(list(self.shape(outline.outline(per, dict.fromkeys(per, 792.0)))), ["CT1", "CT2", "CT3", "CT4"])
        found = self.read(["1. Find the sum.", "2. Find the limit.", *body], [bold("Free Response: isPrime [15 pts]"), *body])
        self.assertEqual(found["problems"][1]["mixed"][0], 2)                     # said, and not called problem 2
        self.assertIn("带分数的标题", found["problems"][1]["why"][0])

    def test_one_line(self):
        read = lambda t: (lambda l: l and (l.kind, l.id, l.points))(outline.label(t))
        for text, want in {"\u200b3.\u200b Find": ("n", "3", None), "Exercise 2.4 Show": ("n.n", "2.4", None),
                           "3A-1 Find": ("n.n", "3A-1", None), "1pt 1.3 Write": ("n.n", "1.3", 1),
                           "IV. Prove": ("A", "IV", None), "Problem 2 (15) Find": ("n", "2", 15),
                           "(a, 6 pts) Find": ("a", "a", 6), "[8]  1. (a) For what": ("n", "1", 8),
                           "Problem 1   20": None, "3  17  2": None, "231=5+6": None, "A graph is": None,
                           "e.g. this": None, "(3 points) Find": None, "Problem 6 covers rings": None}.items():
            with self.subTest(text):
                self.assertEqual(read(text), want)

    def test_numbered_titles_with_tasks_under_them(self):
        bold = "hebo"
        found = self.read([(72, "1 Union Find (15 points)", bold), "Consider the forest below.",
                           (72, "10pts Task 1.1 Draw the tree.", bold), "Use the picture.",
                           (72, "5pts Task 1.2 Give its height.", bold)],
                          [(72, "2 Hash Tables (5 points)", bold), (72, "5pts Task 2.1 Insert 7.", bold)])
        self.assertEqual(self.shape(found), {"1": ["1.1", "1.2"], "2": ["2.1"]})
        self.assertEqual([p["points"] for p in found["problems"]], [15, 5])

    def test_cover_instructions_and_score_table_are_no_problems(self):
        cover = ["Name:", "1. Do not open this exam.", "2. Calculators are not allowed.", "3. Show your work.",
                 "Problem 1 2 3 Total", "Points 20 30 50 100"]
        found = self.read(cover, ["1. (20 points) Find x.", (90, "(a) if x is even"), (90, "(b) if x is odd")],
                          ["2. (30 points) Find y."], ["3. (50 points) Find z."])
        self.assertEqual(self.shape(found), {"1": ["a", "b"], "2": [], "3": []})
        self.assertEqual([p["start"][0] for p in found["problems"]], [2, 3, 4])
        self.assertEqual((found["total"], found["why"]), (100, []))

    def test_code_lines_and_truth_tables_are_no_problems(self):
        code = [(72, f"{n}  int x{n} = {n};", "cour") for n in range(1, 6)]
        table = ["P Q", "1 1 0", "1 0 1", "0 1 1"]
        found = self.read(["1. What does this code print?", *code], ["2. Fill in the truth table.", *table])
        self.assertEqual(self.shape(found), {"1": [], "2": []})

    def test_numbering_that_starts_over_gives_sections(self):
        found = self.read([(72, "Part A", "hebo"), "1. Find x.", "2. Find y.", "3. Find z."],
                          [(72, "Part B", "hebo"), "1. Prove P.", "2. Prove Q."])
        self.assertEqual([(p["section"], p["q"]) for p in found["problems"]],
                         [("Part A", "1"), ("Part A", "2"), ("Part A", "3"), ("Part B", "1"), ("Part B", "2")])

    def test_numbers_inside_problem_n_are_parts(self):
        found = self.read(["Problem 1. Definitions", (90, "1. Define a group."), (90, "2. Define a ring."),
                           "Problem 2. Theorems", (90, "1. State Fermat's theorem."), (90, "2. State Wilson's theorem."),
                           (90, "3. State Euler's theorem.")])
        self.assertEqual(self.shape(found), {"1": ["1", "2"], "2": ["1", "2", "3"]})

    def test_doubts_name_the_problem_and_the_page(self):
        found = self.read(["This exam has 4 problems. Total: 60 points."], ["1. (10 points) Find x."],
                          ["2. (20 points) Find y.", (90, "(a) one"), (90, "(b) two"), (90, "(d) four")],
                          ["4. (20 points) Find z."])
        why = " ".join(found["why"] + [w for p in found["problems"] for w in p["why"]])
        for words in ("题号从 2 跳到 4（第 4 页）", "封面说有 4 题，认出 3 题", "加起来是 50，封面总分是 60",
                      "小问从 b 跳到 d（第 3 页）"):
            self.assertIn(words, why)
        self.assertEqual(self.read(["Notes about angles."])["why"], [outline.NONE_FOUND])

    def test_what_follows_the_last_problem(self):
        full = ["1. Find x."] + [f"so x is less than {k}" for k in range(20)] + ["2. Find y.", "First we look at z."]
        more = [f"then z is less than {k}" for k in range(12)]
        self.assertEqual(self.read(full, more)["problems"][-1]["end"][0], 2)                  # the text simply goes on
        for title in ((72, "Integrals", "hebo"), "Question", "INTEGRALS"):            # something else: say so
            last = self.read(full, [title] + more)["problems"][-1]
            self.assertEqual(last["end"][0], 1, title)
            self.assertIn("第 2 页还有内容没有算进来", " ".join(last["why"]), title)
        self.assertEqual(self.read(full, ["Selected library functions"] + more)["problems"][-1]["why"], [])

    def test_a_book_of_the_kit_goes_by_its_name_lines(self):
        name = lambda text: (72, text, "hebo")
        found = self.read([name("Rec 19 Q3"), "3. Find x.", "(a) First.", "(b) Then.", name("HW 5 Q2"), "2. Find y."],
                          [name("HW 5 Q2 continued"), "(b) Again.", name("HW 5 Q7"), "Find z.", name("HW 5 Warm-Up"), "Find w."])
        self.assertEqual([(p.get("section"), p["q"], len(p["parts"])) for p in found["problems"]],
                         [("Rec 19", "3", 2), ("HW 5", "2", 0), ("HW 5", "7", 0), ("HW 5", "Warm-Up", 0)])
        self.assertEqual(found["why"], [])

    def test_a_list_corrected_by_hand_is_used_from_then_on(self):
        path = self.pdf(["1. Find x.", "2. Find y."])
        kept = outline.kept_at(path)
        self.assertEqual(outline.of_pdf(path), outline.of_pdf(path))
        text = kept.read_text(encoding="utf-8")
        mine = json.loads(text)
        mine["problems"] = [{"q": "1", "start": [1, 100]}, {"q": "2", "start": [1, 150], "points": 5}]
        kept.write_text(json.dumps(mine), encoding="utf-8")
        found = outline.of_pdf(path)
        self.assertEqual([p["end"] for p in found["problems"]], [[1, 150], [1, 1e4]])
        self.assertEqual((found["problems"][0]["parts"], found["problems"][1]["points"]), ([], 5))
        kept.write_text(text.replace('"made": "', '"made": "old'), encoding="utf-8")
        self.assertEqual(outline.of_pdf(path)["problems"][0]["start"], json.loads(text)["problems"][0]["start"])


if __name__ == "__main__":
    unittest.main()
