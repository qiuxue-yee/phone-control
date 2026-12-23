"""review.py: circles and lost points are kept by themselves, and come back as a practice book."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

import outline
import review
from fixtures import exam

CUTS = {"1": [[2, 100, 300]], "2": [[3, 100, 500]], "3": [[4, 300, 500]]}


class Review(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.home = self.dir / "review"
        kept = mock.patch.object(outline, "KEPT", self.dir / "outlines")
        kept.start()
        self.addCleanup(kept.stop)
        self.pdf = Path(exam(self.dir / "exam.pdf"))
        self.packet = self.dir / "packet"
        self.packet.mkdir()
        for name in ("study.png", "study-001.png"):
            Image.new("RGB", (20, 20), "white").save(self.packet / name)

    def circle(self, ident, *problems, part=None, book="Practice", source="G:/GoodNotes/15241/Practice.goodnotes", sure=True):
        paper = SimpleNamespace(path=self.pdf, name=book, source=source)
        on = {"problems": [{"name": p, "cuts": CUTS[p]} for p in problems], "part": part, "sure": sure}
        review.asked(ident, (paper, on), self.packet, self.home)

    def graded(self, sha="s1", **scores):
        out = self.dir / "graded"
        out.mkdir(exist_ok=True)
        (out / "original-1.pdf").write_bytes(self.pdf.read_bytes())
        exam(out / "solution.pdf", answers=True)
        task = lambda p, points, bonus=False: {"problem": p, "points": points, "bonus": bonus, "paper": "original-1.pdf",
                                               "context": [], "regions": CUTS[p]}
        tasks = {"1.1": task("1", 4), "2.1": task("2", 8), "2.3": task("2", 2, True), "3": task("3", 6)}
        rows = {k: {"score": scores.get("q" + k.replace(".", "_"), t["points"]), "reason": "没说为什么", "fix": "写出来"}
                for k, t in tasks.items()}
        meta = {"title": "Practice", "materials": {"submission.pdf": {"sha256": sha}}, "tasks": tasks,
                "course": str(self.dir / "21-241"), "from": ""}
        return review.lost(out, meta, rows, self.home)

    def test_circles_and_lost_points_meet_at_the_problem(self):
        self.circle("a", "2", part="2.1")
        self.circle("b", "1", "2")                                                # across the line between two problems
        self.circle("c", "3")
        self.assertEqual(self.graded(q1_1=1, q2_1=8, q2_3=0, q3=None), 1)         # no bonus, nothing that is unclear
        problems, unplaced = review.gather(self.home)
        self.assertEqual([(p["problem"], p["asked"], len(p["lost"]), p["must"]) for p in problems],
                         [("1", 1, 1, True), ("2", 2, 0, True), ("3", 1, 0, False)])
        self.assertEqual(unplaced, [])
        self.assertEqual(len(list((self.home / "pdf").glob("*.pdf"))), 2)         # the paper once, and its answers
        text = review.table(problems, unplaced, self.home)
        self.assertIn("| Practice | 1 ★ | 1 | 1.1 1/4 | 没说为什么 |", text)
        self.assertIn("| Practice | 3 | 1 |  |  |", text)

    def test_grading_again_replaces_the_first_time(self):
        self.graded(q1_1=1, q3=2)
        self.graded(q3=5)
        self.assertEqual([(p["problem"], p["lost"][0]["score"]) for p in review.gather(self.home)[0]], [("3", 5)])
        self.graded(q3=6)
        self.assertEqual(review.gather(self.home)[0], [])
        self.graded("another", q1_1=0)                                            # the same paper written once more
        self.assertEqual([p["problem"] for p in review.gather(self.home)[0]], ["1"])

    def test_a_circle_nobody_could_place_keeps_its_picture(self):
        review.asked("x", None, self.packet, self.home)
        self.circle("y", "1", sure=False)
        problems, unplaced = review.gather(self.home)
        self.assertEqual((problems, [u["id"] for u in unplaced]), ([], ["x", "y"]))
        self.assertEqual(len(list((self.home / "pictures").glob("*.png"))), 4)
        self.assertIn("x-1.png", review.table(problems, unplaced, self.home))

    def test_which_course_and_since_when(self):
        self.circle("a", "1")
        self.circle("b", "2", book="HW 03", source="G:/GoodNotes/21-259/HW 03.goodnotes")
        ask = lambda **k: [p["book"] for p in review.gather(self.home, **k)[0]]
        self.assertEqual(ask(what="21-241"), ["Practice"])                        # its folder is misspelled 15241
        self.assertEqual(ask(what="21-259"), ["HW 03"])
        self.assertEqual(ask(what="hw 03"), ["HW 03"])
        self.assertEqual(ask(what="21-127"), [])
        self.assertEqual(ask(since="2999-01-01"), [])
        with (self.home / "log.jsonl").open("a", encoding="utf-8") as f:
            f.write('{"kind": "ask')                                              # the power went out here
        self.assertEqual(len(ask()), 2)
        self.assertIn("还没有记录", review.table(*review.gather(self.dir / "nothing")))

    def test_the_book_has_those_problems_and_their_answers(self):
        self.circle("a", "3")
        self.graded(q1_1=1)
        self.circle("c", "1")
        made = review.spec(review.gather(self.home)[0], self.home)
        items = made["sections"][0]["items"]
        self.assertEqual([(i["label"], i.get("must", False)) for i in items], [("Practice Q1", True), ("Practice Q3", False)])
        self.assertTrue(all(i["answer"] != "missing" for i in items))
        problems = review.gather(self.home)[0]
        problems[0]["problem"] = "99"                                             # not on the kit's list: cut where it was
        item = review.spec(problems, self.home)["sections"][0]["items"][0]
        self.assertEqual((item["label"], item["subs"][0]["parts"][0]["page"], item["answer"]), ("Practice Q99", 2, "missing"))

    def test_command(self):
        self.circle("a", "3")
        target, out = self.dir / "spec" / "review.json", io.StringIO()
        with mock.patch.object(review, "HOME", self.home), contextlib.redirect_stdout(out):
            self.assertEqual(review.cli(["21-241", "--spec", str(target)]), 0)
        self.assertIn("Practice", out.getvalue())
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["sections"][0]["items"][0]["label"], "Practice Q3")


if __name__ == "__main__":
    unittest.main()
