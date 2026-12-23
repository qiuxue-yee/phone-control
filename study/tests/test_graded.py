"""Grading: the package for one answer paper, whatever the course, and the report made from its scores."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf as fitz

import outline
from fixtures import answered, backup, exam
from graded.prepare import VERDICTS, dump, prepare
from graded.report import load, report, session

STROKE = [(200, 240), (260, 244), (300, 238)]


class Graded(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        kept = mock.patch.object(outline, "KEPT", self.dir / "outlines")
        kept.start()
        self.addCleanup(kept.stop)
        self.course = self.dir / "15-000"
        for folder in ("Questions", "Solutions"):
            (self.course / folder).mkdir(parents=True)
        (self.course / "course.md").write_text("", encoding="utf-8")
        self.exam = exam(self.course / "Questions/practice.pdf")
        self.answers = exam(self.course / "Solutions/practice-sol.pdf", answers=True)

    def prepared(self, file, **more):
        out = prepare(file, root=self.dir / "runs", **more)
        return out, load(out / "manifest.json"), load(out / "template.json")

    def notebook(self, name="Questions/practice.goodnotes", pages=None, pdf=None):
        pages = pages or [{"source": 1}, {"source": 2}, {"source": 3, "strokes": [STROKE, [(100, 400), (300, 420)]]},
                          {"strokes": [[(100, 100), (300, 120)], [(100, 200), (300, 220)]]}, {"source": 4}, {"source": 5}]
        backup(self.course / name, pdf or Path(self.exam).read_bytes(), pages)
        return self.course / name

    def scored(self, out, template, **scores):
        for k, item in template["items"].items():
            item.update(score=0, evidence="空白", reason="没写", fix="照答案写")
        for k, v in scores.items():
            template["items"][k].update(v)
        dump(out / "scores.json", template)
        return out / "scores.json"

    def test_notebook(self):
        out, meta, template = self.prepared(self.notebook())
        self.assertEqual({k: (t["points"], t["bonus"]) for k, t in meta["tasks"].items()},
                         {"1.1": (4, False), "1.2": (10, False), "2.1": (8, False), "2.2": (12, False), "2.3": (2, True),
                          "3": (6, False)})
        self.assertEqual((meta["total"], meta["printed_total"], meta["why"]), (40, 40, []))
        self.assertEqual({k: t["ink"] for k, t in meta["tasks"].items() if t["ink"]}, {"2.1": 1, "2.2": 1})
        self.assertEqual(meta["tasks"]["2.2"]["refs"], [5])                       # printed page 4 is page 5 of the file
        self.assertEqual([c[0] for c in meta["tasks"]["2.2"]["context"]], [3])    # the shared stem
        self.assertEqual(meta["written"], [4])                                    # blank paper put in
        self.assertEqual({k: t["solution"]["page"] for k, t in meta["tasks"].items()},
                         {"1.1": 2, "1.2": 2, "2.1": 3, "2.2": 3, "2.3": 4, "3": 4})
        self.assertEqual(template["items"]["3"]["pages"], [])
        self.assertIn("手写页 4", template["items"]["3"]["evidence"])
        self.assertTrue((out / "page-4.png").exists())

    def test_exported_pdf_and_scan(self):
        file = self.course / "Questions/mine.pdf"
        answered(file, self.exam)
        _, meta, _ = self.prepared(file, solution=self.answers)
        self.assertEqual([k for k, t in meta["tasks"].items() if t["ink"]], ["2.1", "2.2"])
        self.assertEqual(meta["tasks"]["2.2"]["pages"], [4])                      # after the scratch page
        with fitz.open(file) as doc, fitz.open() as scan:                         # skewed, with blank backs
            for page in doc:
                view = page.get_pixmap(dpi=140)
                from PIL import Image
                im = Image.frombytes("RGB", (view.width, view.height), view.samples).rotate(.7, fillcolor="white")
                data = io.BytesIO()
                im.save(data, "JPEG", quality=75)
                p = scan.new_page(width=612, height=792)
                p.insert_image(p.rect, stream=data.getvalue())
                scan.new_page(width=612, height=792)
            scan.save(self.course / "Questions/scan.pdf")
        _, meta, _ = self.prepared(self.course / "Questions/scan.pdf", original=self.exam, solution="none")
        self.assertEqual({k: t["pages"] for k, t in meta["tasks"].items()},
                         {"1.1": [3], "1.2": [3], "2.1": [7], "2.2": [7], "2.3": [9], "3": [9]})
        self.assertEqual([k for k, t in meta["tasks"].items() if t["ink"]], ["2.1", "2.2"])
        self.assertNotIn("solution.pdf", meta["materials"])

    def test_homework_on_blank_paper(self):
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        for y, text in ((80, "Homework 7"), (120, "1. Find the sum of the series."), (160, "2. Let f be continuous."),
                        (180, "(a) Show it is bounded."), (200, "(b) Is the converse true?")):
            page.insert_text((72, y), text, fontsize=11)
        problems = self.course / "Questions/HW 07.pdf"
        doc.save(problems)
        ruled = fitz.open()
        ruled.new_page(width=612, height=792).draw_line((50, 100), (560, 100))
        written = [{"source": 1, "strokes": [STROKE] * 3}, {"source": 1, "strokes": [STROKE] * 3}]
        out, meta, template = self.prepared(self.notebook("Homework 7 mine.goodnotes", written, ruled.tobytes()),
                                            original=problems)
        self.assertEqual(list(meta["tasks"]), ["1", "2(a)", "2(b)"])
        self.assertEqual((meta["total"], meta["written"]), (None, [1, 2]))
        with self.assertRaisesRegex(ValueError, "--original"):
            self.prepared(self.notebook("Homework 9.goodnotes", written, ruled.tobytes()))
        # no points printed: right, partly, wrong; no total is made up
        path = self.scored(out, template, **{"1": {"score": "对", "pages": [1]}, "2(a)": {"score": "部分对", "pages": [1, 2]},
                                             "2(b)": {"score": "错", "pages": []}})
        text = report(out, path).read_text(encoding="utf8")
        self.assertIn("对 1　部分对 1　错 1", text)
        self.assertNotIn("总分　", text)
        self.scored(out, template, **{"1": {"score": 5, "pages": [1]}})
        with self.assertRaisesRegex(ValueError, VERDICTS[1]):
            report(out, path)

    def test_the_answers_must_be_this_papers(self):
        other = exam(self.dir / "other-sol.pdf", answers=True, shift=1)
        self.assertEqual(self.prepared(self.notebook(), solution=other)[1]["materials"]["solution.pdf"]["name"], "other-sol.pdf")
        doc = fitz.open()
        doc.new_page().insert_text((72, 90), "7. Something else.")
        doc.save(self.dir / "wrong.pdf")
        with self.assertRaisesRegex(ValueError, "对不上"):
            self.prepared(self.notebook(), solution=self.dir / "wrong.pdf")
        (self.course / "Solutions/practice-sol.pdf").write_bytes((self.dir / "wrong.pdf").read_bytes())
        _, meta, _ = self.prepared(self.notebook())                               # found by name only: said, not used
        self.assertNotIn("solution.pdf", meta["materials"])
        self.assertIn("没有用上", meta["why"][0])

    def test_report(self):
        out, meta, template = self.prepared(self.notebook())
        path = self.scored(out, template, **{
            "2.1": {"score": 6.5, "evidence": "第 3 页写了 O(n)", "reason": "没说为什么", "fix": "每次循环是常数"},
            "2.2": {"score": 12, "pages": [3, 4], "reason": "全对"}, "2.3": {"score": 1, "pages": [5]},
            "3": {"score": None, "evidence": "第 4 页最后一行看不清"}})
        text = report(out, path).read_text(encoding="utf8")
        for words in ("**总分　18.5 / 40**　另有加分 1　还有 6 分待确认", "| 2 | 19.5 | 20 + 2 |", "### 2.1 · 6.5 / 8",
                      "第一处错　没说为什么", "改法　每次循环是常数", "[答卷 3](page-3.png) · [答卷 4](page-4.png)", "[附页 5]",
                      "待确认　3", "按官方答案批", "### 1.1 · 0 / 4"):
            self.assertIn(words, text)
        first = (self.course / "output/practice-批改.md").read_text(encoding="utf8")
        self.assertIn("](file:///", first)
        report(out, path)
        self.assertTrue((self.course / "output/practice-批改-v2.md").exists())     # the first one stays

    def test_bad_scores_are_refused(self):
        out, meta, template = self.prepared(self.notebook())
        whole = json.dumps(template)
        for k, change, words in (("2.1", {"score": 9}, "越界"), ("2.1", {"score": -1}, "越界"), ("2.1", {"score": True}, "越界"),
                                 ("2.1", {"score": float("nan")}, "越界"), ("2.1", {"evidence": " "}, "证据"),
                                 ("2.1", {"fix": ""}, "改法"), ("2.1", {"pages": [99]}, "页码"),
                                 ("3", {"score": 3, "pages": []}, "第几页")):
            path = self.scored(out, json.loads(whole), **{k: change})
            with self.subTest(change), self.assertRaisesRegex(ValueError, words):
                report(out, path)
        short = json.loads(whole)
        short["items"].pop("3")
        with self.assertRaisesRegex(ValueError, "漏题"):
            report(out, self.scored(out, short))
        other = json.loads(whole)
        other["submission_sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "答卷版本"):
            report(out, self.scored(out, other))
        path.write_text('{"items":{"2.1":1,"2.1":2}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重复"):
            report(out, path)
        (out / "solution.pdf").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "材料已变更"):
            report(out, self.scored(out, json.loads(whole)))

    def test_where_to_grade_is_a_setting(self):
        from session import settings
        self.assertEqual(settings(self.dir)["grade"], "here")
        self.assertEqual(settings(self.dir, {"grade": "codex"})["grade"], "codex")
        with self.assertRaisesRegex(ValueError, "here/codex"):
            settings(self.dir, {"grade": "elsewhere"})

    def test_codex_only_gets_a_paper_that_is_clear(self):
        never = lambda *a, **kw: self.fail()
        blank, _, _ = self.prepared(self.notebook(pages=[{"source": n} for n in range(1, 6)]))
        with self.assertRaisesRegex(ValueError, "笔迹"):
            session(blank, runner=never)
        out, meta, _ = self.prepared(self.notebook())
        dump(out / "manifest.json", {**meta, "why": ["题号从 2 跳到 4"]})
        with self.assertRaisesRegex(ValueError, "可疑"):
            session(out, runner=never)


if __name__ == "__main__":
    unittest.main()
