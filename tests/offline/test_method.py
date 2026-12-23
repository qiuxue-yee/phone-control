"""phone_control.method: anchors, cutting detours, saving, and the agent doing a saved method without the model."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phone_control import agent as ag, budget, method as M  # noqa: E402
from test_agent import Checker, reply, scripted  # noqa: E402

W, H = 800, 600


def screen(seed: int, marks=()) -> Image.Image:
    """A textured screen (so small pictures match in one place only) with MARKS: (x, y, seed) squares."""
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 60, (H, W), dtype=np.uint8) + np.uint8(seed * 37 % 200)   # each screen its own grey
    img = Image.fromarray(base).convert("RGB")
    d = ImageDraw.Draw(img)
    for x, y, s in marks:
        r = np.random.default_rng(s).integers(80, 255, (30, 30), dtype=np.uint8)
        img.paste(Image.fromarray(r).convert("RGB"), (int(x * W) - 15, int(y * H) - 15))
    return img


def item(text, x, y):
    return {"text": text, "x": x, "y": y, "w": 0.06, "h": 0.03}


class Anchors(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def keep(self, a):
        if a.get("patch") is not None:
            a["patch"].save(self.dir / "p.png")
            a["patch"] = "p.png"
        return a

    def test_text_anchor_moves_with_the_text(self):
        a = self.keep(M.anchor_for(0.30, 0.42, screen(1, [(0.3, 0.42, 7)]), [item("测速A", 0.30, 0.50), item("完成", 0.9, 0.1)]))
        self.assertEqual(a["text"], "测速A")
        self.assertAlmostEqual(a["dy"], -0.08)
        # the folder now sits elsewhere: tap where its label is now, the same offset above it
        now = screen(2, [(0.6, 0.32, 7)])
        pt, how = M.find(a, now, [item("测速A", 0.60, 0.40)], None, self.dir)
        self.assertEqual(pt, [0.6, 0.32])
        # renamed by the args: the label is found by its new text
        pt, _ = M.find(a, now, [item("复习", 0.60, 0.40)], {"测速A": "复习"}, self.dir)
        self.assertEqual(pt, [0.6, 0.32])
        # the text is there but something else is at the spot (same text, args unchanged): refused
        other = screen(3, [(0.6, 0.32, 99)])
        pt, how = M.find(a, other, [item("测速A", 0.60, 0.40)], None, self.dir)
        self.assertIsNone(pt)
        self.assertIn("does not look", how)

    def test_picture_alone_must_be_unique(self):
        a = self.keep(M.anchor_for(0.05, 0.07, screen(1, [(0.05, 0.07, 5)]), []))
        self.assertNotIn("text", a)
        pt, how = M.find(a, screen(1, [(0.05, 0.07, 5)]), [], None, self.dir)
        self.assertEqual([round(v, 2) for v in pt], [0.05, 0.07])
        pt, how = M.find(a, screen(1, []), [], None, self.dir)
        self.assertIsNone(pt)
        pt, how = M.find(a, screen(1, [(0.5, 0.5, 5), (0.8, 0.8, 5)]), [], None, self.dir)
        self.assertIsNone(pt)
        self.assertIn("more than one", how)
        # alike in many places (one found first, up the screen), but also right where it was: tap where it was
        tile = np.random.default_rng(3).integers(100, 140, (20, 20), dtype=np.uint8)
        plain = Image.fromarray(np.tile(tile, (H // 20, W // 20))).convert("RGB")     # the same everywhere
        b = self.keep(M.anchor_for(0.8, 0.8, plain, []))
        pt, how = M.find(b, plain, [], None, self.dir)
        self.assertEqual(pt, [0.8, 0.8])
        self.assertIn("same place", how)

    def test_fill_longest_first(self):
        self.assertEqual(M.fill("测速A2 和 测速A", {"测速A": "X", "测速A2": "Y"}), "Y 和 X")


class Detours(unittest.TestCase):
    def sig(self, n):
        return ag.signature(screen(n))

    def test_in_and_out_is_cut(self):
        r = M.Recorder()
        r.observe(self.sig(1)); r.action(["tap", "0.1", "0.1"])        # top -> select mode
        r.observe(self.sig(2)); r.action(["tap", "0.2", "0.2"])        # open a folder to look
        r.observe(self.sig(3)); r.action(["tap", "0.05", "0.05"])      # back
        r.observe(self.sig(2)); r.action(["tap", "0.3", "0.3"])        # the same screen as before: what came between goes
        r.observe(self.sig(4))
        self.assertEqual([s["argv"][1] for s in r.steps()], ["0.1", "0.3"])

    def test_typing_in_between_is_kept(self):
        r = M.Recorder()
        r.observe(self.sig(1)); r.action(["tap", "0.1", "0.1"])
        r.observe(self.sig(2)); r.action(["type", "测速A2"]); r.action(["key", "enter"])
        r.observe(self.sig(1))                                          # a rename hardly changes the screen
        self.assertEqual(len(r.steps()), 3)

    def test_same_screen_right_after_is_kept_and_zoom_dropped(self):
        r = M.Recorder()
        r.observe(self.sig(1)); r.action(["tap", "0.1", "0.1"]); r.action(["zoom", "0", "0", "1", "1"])
        r.observe(self.sig(1)); r.action(["tap", "0.2", "0.2"])         # a tick: the screen barely changed
        self.assertEqual([s["argv"][1] for s in r.steps()], ["0.1", "0.2"])


class Device:
    """Screens by number; a tap at a mark's spot goes to that mark's target screen. `look` reads the screen's text."""

    def __init__(self, tmp, screens, start=0):
        self.tmp, self.screens, self.i, self.n = tmp, screens, start, 0
        self.calls = []

    def __call__(self, cmd, args):
        self.calls.append((cmd, list(args)))
        sc = self.screens[self.i]
        if cmd == "shot":
            self.n += 1
            p = self.tmp / f"s{self.n}.png"
            screen(self.i, [(x, y, s) for x, y, s, _ in sc["marks"]]).save(p)
            return {"ok": True, "result": str(p)}
        if cmd == "look":
            return {"ok": True, "result": sc.get("text", [])}
        if cmd == "tap":
            x, y = float(args[0]), float(args[1])
            for mx, my, _, to in sc["marks"]:
                if abs(mx - x) < 0.02 and abs(my - y) < 0.02:
                    if sc.get("danger") and "--confirm" not in args:
                        return {"ok": True, "result": {"blocked": f"'{sc['danger']}' looks like a delete action"}}
                    self.i = to
            return {"ok": True, "result": {"tapped": args}}
        return {"ok": True, "result": {cmd: args}}


class Replay(unittest.TestCase):
    # 0 top: an icon (no text) at the top left -> 1; a folder icon above the label 测速A -> 2
    # 1 menu: "笔记本" -> 3;   2 inside the folder;   3 done
    SCREENS = [{"marks": [(0.05, 0.07, 11, 1)], "text": []},
               {"marks": [(0.5, 0.3, 12, 3)], "text": [item("笔记本", 0.5, 0.3)]},
               {"marks": [], "text": []},
               {"marks": [], "text": [item("完成了", 0.5, 0.5)]}]

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.ledger = budget.Ledger(self.tmp / "usage.json")
        self.mdir = self.tmp / "methods"
        self._dir = M.METHOD_DIR
        M.METHOD_DIR = self.mdir
        self.addCleanup(lambda: setattr(M, "METHOD_DIR", self._dir))

    def agent(self, card, phone, ask, checker, name="job-0001"):
        folder = self.tmp / name
        folder.mkdir()
        return ag.Agent(ag.load_card(card), folder, phone, ask=ask, checker=checker, ledger=self.ledger)

    def record(self):
        dev = Device(self.tmp, self.SCREENS)
        ask = scripted({"thought": "", "actions": ["tap 0.05 0.07"]}, {"thought": "", "actions": ["zoom 0 0 1 1"]},
                       {"thought": "", "actions": ["tap 0.5 0.3"]}, {"thought": "", "done": "好了"})
        card = {"goal": "g", "success": "s", "verify": {"type": "apps", "has": ["x"]}, "app": "Goodnotes"}
        a = self.agent(card, dev, ask, Checker(lambda: dev.i == 3), "job-rec1")
        out = a.run()
        self.assertEqual(out["status"], "done")
        self.assertIn("trace", out)
        return Path(out["folder"])

    def test_record_save_and_do_it_without_the_model(self):
        job = self.record()
        trace = json.loads((job / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual([s["argv"] for s in trace["steps"]], [["tap", "0.05", "0.07"], ["tap", "0.5", "0.3"]])
        self.assertEqual(trace["steps"][1]["anchor"]["text"], "笔记本")
        saved = M.save(job, "gn-test", ["笔记本"], self.mdir)
        self.assertEqual(saved["steps"], 2)
        self.assertEqual(M.listing(self.mdir)[0]["name"], "gn-test")
        with self.assertRaises(M.MethodError):
            M.save(job, "gn-test", ["不存在"], self.mdir)
        dev = Device(self.tmp, self.SCREENS)
        asked = []
        card = {"goal": "g", "success": "s", "verify": {"type": "apps", "has": ["x"]}, "app": "Goodnotes",
                "method": {"name": "gn-test", "args": {}}}
        out = self.agent(card, dev, lambda m, e: asked.append(1) or reply({"done": "?"}),
                         Checker(lambda: dev.i == 3), "job-rep1").run()
        self.assertEqual(out["status"], "done", out["result"])
        self.assertEqual(out["turns"], 0)
        self.assertEqual(asked, [])
        self.assertIn("没调用模型", out["result"])

    def test_hand_over_when_a_spot_is_missing(self):
        M.save(self.record(), "gn-test", [], self.mdir)
        screens = [dict(s) for s in self.SCREENS]
        screens[1] = {"marks": [(0.5, 0.3, 13, 3)], "text": [item("笔记本二", 0.5, 0.3)]}   # the menu is different
        dev = Device(self.tmp, screens)
        ask = scripted({"thought": "", "actions": ["tap 0.5 0.3"]}, {"thought": "", "done": "好了"})
        card = {"goal": "g", "success": "s", "verify": {"type": "apps", "has": ["x"]}, "app": "Goodnotes",
                "method": {"name": "gn-test"}}
        out = self.agent(card, dev, ask, Checker(lambda: dev.i == 3), "job-rep2").run()
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["turns"], 2)                              # the model finished it
        self.assertIn("saved method (gn-test)", ask.asked[0])
        self.assertIn("step 2", ask.asked[0])

    def test_danger_in_a_method_needs_the_card(self):
        screens = [{"marks": [(0.6, 0.17, 21, 1)], "text": [item("废纸篓", 0.6, 0.17)], "danger": "废纸篓"},
                   {"marks": [], "text": []}]
        dev = Device(self.tmp, screens)
        card = {"goal": "g", "success": "s", "verify": {"type": "apps", "has": ["x"]}, "app": "Goodnotes",
                "allow": {"words": ["废纸篓"], "app": "Goodnotes"}}
        ask = scripted({"thought": "", "actions": ["tap 0.6 0.17"]}, {"thought": "", "done": "好了"})
        out = self.agent(card, dev, ask, Checker(lambda: dev.i == 1), "job-rec2").run()
        self.assertEqual(out["status"], "done")
        M.save(Path(out["folder"]), "gn-trash", [], self.mdir)
        self.assertTrue(json.loads((self.mdir / "gn-trash" / "method.json").read_text(encoding="utf-8"))["steps"][0]["danger"])
        # without the allow on the new card the method's dangerous tap is refused like the model's
        dev = Device(self.tmp, screens)
        bare = {k: v for k, v in card.items() if k != "allow"}
        out = self.agent({**bare, "method": {"name": "gn-trash"}}, dev, lambda m, e: reply({"done": "?"}),
                         Checker(lambda: dev.i == 1), "job-rep3").run()
        self.assertEqual(out["status"], "blocked")
        dev = Device(self.tmp, screens)
        out = self.agent({**card, "method": {"name": "gn-trash"}}, dev, lambda m, e: reply({"done": "?"}),
                         Checker(lambda: dev.i == 1), "job-rep4").run()
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["turns"], 0)

    def test_card_names_a_method_that_exists(self):
        with self.assertRaises(ag.CardError):
            ag.load_card({"goal": "g", "success": "s", "readonly": True, "method": {"name": "no-such"}})
        with self.assertRaises(ag.CardError):
            ag.load_card({"goal": "g", "success": "s", "readonly": True, "method": "gn-test"})


if __name__ == "__main__":
    unittest.main()
