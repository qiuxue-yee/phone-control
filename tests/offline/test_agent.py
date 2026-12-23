"""phone agent: the card, the actions DeepSeek may send, the program's progress checks, the danger count check,
"done" decided by the PC, and the three 12/19 and five 12/20 failures replayed. No device, no network, no key."""
from unittest import mock
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["PHONE_OFFLINE"] = "1"

from PIL import Image, ImageDraw  # noqa: E402

from phone_control import agent as ag  # noqa: E402
from phone_control import budget  # noqa: E402

REPLAY = ROOT / "tests" / "replay" / "delegate"

# What the 12/19 logs hold, reduced to what the program sees (kept here so the test runs without tests/replay/):
# 20261219_164116 (Photos, select the oldest 929): the date each reply reported, one per turn; the target is the
# oldest end, so the date should get EARLIER. The run went the wrong way for 26 of its 28 actions.
PHOTOS_READINGS = ["2026年12月15", "2019年8月13日", "2024年4月17日", "2024年10月7日", "2025年6月22日",
                   "2025年9月26日", "2025年12月", None, "2026 年 1 月", "2026年4月17日"]
# 20261219_161824 (Shortcuts, remove one filter condition): 45 one-action turns of add / delete in a circle.
SHORTCUT_ACTIONS = (["tap 删除 --nth 0"] * 2 + ["tap 添加筛选条件", "look", "look", "tap 添加筛选条件", "tap 添加筛选条件"]
                    + ["tap 删除 --nth 0"] * 5 + ["tap 相簿", "tap 相簿"] + ["tap 删除 --nth 0"] * 4
                    + ["tap 添加筛选条件", "tap 删除", "look", "tap 删除 --nth 0", "tap 添加筛选条件", "tap 删除", "tap 删除"])
# 20261219_163549 (Photos, read the sort order): name taps that landed in the wrong place.
PHOTOS_NAME_TAPS = ["tap 排序和筛选", "tap 返回", "back"]


def card(**kw):
    c = {"goal": "选中 3 月的照片", "success": "已选择 N 项", "max_steps": 40}
    c.update(kw)
    if "verify" not in c:
        c.setdefault("readonly", True)              # the older tests: a card with no PC check is a read-only one
    return ag.load_card(c)


class FakeReply(SimpleNamespace):
    pass


def reply(obj, cny=0.001):
    return FakeReply(ok=True, json=obj, text=json.dumps(obj, ensure_ascii=False), reason=None, cny=cny)


class FakeDevice:
    """A list of screens (one per date). scroll down = later dates (like the 12/19 library), scroll up = earlier."""

    def __init__(self, tmp: Path, dates: list[str], start: int, count_text: str = "", danger_at=None):
        self.tmp, self.dates, self.i = tmp, dates, start
        self.count_text, self.danger_at = count_text, danger_at
        self.calls: list = []
        self.n = 0

    def image(self):
        img = Image.new("RGB", (300, 400), (20 + 23 * self.i % 230, 90, 160))
        d = ImageDraw.Draw(img)
        for k in range(self.i + 2):
            d.rectangle([10 + 25 * k, 50, 30 + 25 * k, 120 + 10 * self.i], fill=(250, 250, 250))
        return img

    def __call__(self, cmd, args):
        self.calls.append((cmd, list(args)))
        if cmd == "shot":
            self.n += 1
            p = self.tmp / f"shot{self.n}.png"
            self.image().save(p)
            return {"ok": True, "result": str(p)}
        if cmd == "look":
            items = [{"text": self.dates[self.i], "x": 0.5, "y": 0.1, "w": 0.3, "h": 0.03}]
            if self.count_text:
                items.append({"text": self.count_text, "x": 0.5, "y": 0.05, "w": 0.3, "h": 0.03})
            return {"ok": True, "result": items}
        if cmd == "scroll":
            self.i = max(0, min(len(self.dates) - 1, self.i + (1 if args[0] == "down" else -1)))
            return {"ok": True, "result": {"swiped": True}}
        if cmd == "tap":
            if self.danger_at and "--confirm" not in args:
                return {"ok": True, "result": {"blocked": f"'{self.danger_at}' looks like a delete action; ask"}}
            return {"ok": True, "result": {"tapped": args}}
        if cmd == "screen":
            return {"ok": True, "result": "0 设置"}
        return {"ok": True, "result": {cmd: args}}


class Checker:
    def __init__(self, ok_when):
        self.ok_when, self.runs = ok_when, 0

    def start(self):
        return None

    def expected_count(self):
        return 5

    def run(self):
        self.runs += 1
        ok = self.ok_when()
        return {"ok": ok, "why": "核对通过" if ok else "还差"}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.ledger = budget.Ledger(self.tmp / "usage.json")
        self.n = 0

    def agent(self, c, phone, ask, checker=None):
        self.n += 1
        folder = self.tmp / f"agent-{self.n}"
        folder.mkdir()
        self.notified = []
        return ag.Agent(c, folder, phone, ask=ask, checker=checker, ledger=self.ledger,
                        notify=self.notified.append)


class Cards(unittest.TestCase):
    def test_good_card(self):
        c = card(progress={"what": "顶部日期", "toward": "earlier", "area": [0, 0, 1, 0.2]},
                 allow={"words": ["删除"], "count": 928}, budget=2, verify={"type": "photos"})
        self.assertEqual(c["max_steps"], 40)

    def test_bad_cards(self):
        g = {"goal": "g", "success": "s", "readonly": True}
        for bad, word in [({"success": "x"}, "goal"), ({"goal": "x"}, "success"),
                          ({"goal": "g", "success": "s"}, "readonly"),          # 1.2: a PC check or read-only
                          ({"goal": "g", "success": "s", "verify": {"type": "goodnotes", "has": ["A"]}}, "folder"),
                          ({**g, "progress": {"what": "d", "toward": "sideways"}}, "toward"),
                          ({**g, "allow": {"words": ["打开"], "count": 3}}, "不是危险词"),
                          ({**g, "allow": {"words": ["删除"]}}, "count"),
                          ({**g, "budget": 50}, "budget"), ({**g, "verify": {"type": "guess"}}, "verify"),
                          ({**g, "refs": ["C:/no/such.png"]}, "参考图")]:
            with self.assertRaises(ag.CardError) as e:
                ag.load_card(bad)
            self.assertIn(word, str(e.exception))

    def test_card_from_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "卡.json"
            p.write_text(json.dumps({"goal": "g", "success": "s", "readonly": True}, ensure_ascii=False), encoding="utf-8-sig")
            self.assertEqual(ag.load_card(str(p))["goal"], "g")


class Actions(Base):
    def a(self, app=None):
        return self.agent(card(app=app), lambda c, a: {"ok": True}, ask=None)

    def test_positions_and_gestures(self):
        x = self.a("照片")
        for ok in ("tap 0.5 0.3", "long-press 0.1 0.9", "swipe 0.5 0.8 0.5 0.2", "drag 0.1 0.2 0.9 0.2 0.9 0.95 --hold 8",
                   "scroll up", "pause 2", "zoom 0.1 0.1 0.4 0.3", "open 照片", "home", "tap-text 选择"):
            self.assertIsNotNone(x.check(ok)[0], ok)
        for bad, word in (("tap 0.5 1.3", "0 to 1"), ("drag 0.1 0.2 0.9", "wrong number"), ("pause 30", "pause"),
                          ("zoom 0.5 0.5 0.2 0.2", "X1 < X2"), ("tap 0.5 0.5 --confirm", "--confirm"),
                          ("uninstall 微信", "not an action"), ("type 密码 1234", "passwords"), ("scroll left", "scroll")):
            argv, why = x.check(bad)
            self.assertIsNone(argv, bad)
            self.assertIn(word, why)

    def test_names_only_in_trusted_apps(self):
        """12/19 (163549): in 照片, 'tap 排序和筛选' / 'tap 返回' hit the wrong place. Now refused there."""
        x = self.a("照片")
        for cmd in PHOTOS_NAME_TAPS:
            argv, why = x.check(cmd)
            self.assertIsNone(argv, cmd)
            self.assertIn("by position", why)
        self.assertIsNotNone(self.a("设置").check("tap 通用")[0])
        y = self.a("设置")
        y.act(["open", "照片"])                       # opening 照片 makes names untrusted from then on
        self.assertIsNone(y.check("tap 排序和筛选")[0])

    def test_name_taps_said_per_app_and_no_element_walk(self):
        """12-20 (设置): walking the element names every turn scrolled 关于本机 to its end, so the picture no longer
        matched the screen and position taps were refused. No walk now; the prompt says where `tap NAME` works."""
        dev = FakeDevice(self.tmp, ["2024年3月1日"], 0)
        x = self.agent(card(app="照片"), dev, ask=None)
        self.assertIn("NAMES: not in this app", x.prompt(x.observe())[1]["content"][0]["text"])
        y = self.agent(card(app="设置"), dev, ask=None)
        self.assertIn("`tap NAME` works", y.prompt(y.observe())[1]["content"][0]["text"])
        self.assertNotIn("screen", [c for c, _ in dev.calls])
        self.assertIn("--ticks", next(a for c, a in dev.calls if c == "shot"))

    def test_same_failure_three_times_is_forbidden(self):
        x = self.agent(card(), lambda c, a: {"ok": True, "result": {"error": "nothing there"}}, ask=None)
        for _ in range(3):
            x.run_batch(["tap 0.501 0.3"], 0)
        argv, why = x.check("tap 0.5 0.3")
        self.assertIsNone(argv)
        self.assertIn("forbidden", why)
        self.assertIsNotNone(x.check("tap 0.7 0.3")[0])

    def test_text_read_only_when_screen_changed(self):
        dev = FakeDevice(self.tmp, ["a", "b"], 0)
        x = self.agent(card(), dev, ask=None)
        x.observe()
        x.observe()                                   # same screen: no second OCR
        dev.i = 1
        x.observe()
        self.assertEqual([c for c, _ in dev.calls].count("look"), 2)


class ProgressRules(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(ag.parse_reading("2024年3月"), 20240301)
        self.assertEqual(ag.parse_reading("2026 年 1 月"), 20260101)
        self.assertEqual(ag.parse_reading("2024年10月7日–2025年2月14日"), 20241007)
        self.assertEqual(ag.parse_reading("2024-03-05"), 20240305)
        self.assertIsNone(ag.parse_reading("顶部"))
        self.assertEqual(ag.parse_reading("已选择 120 项", "number"), 120)

    def test_photos_wrong_way_is_caught(self):
        """12/19 (164116): the reported dates went later while the oldest end was wanted. The program now says
        'turn round' after 3 such turns and stops after 6, instead of 28 wasted actions."""
        if REPLAY.exists():                          # the embedded readings are what the log says
            rows = [json.loads(ln) for ln in (REPLAY / "20261219_164116.jsonl").read_text(encoding="utf8").splitlines()]
            replies = [r for r in rows if r.get("event") == "llm"]
            self.assertEqual(len(replies), len(PHOTOS_READINGS))
        p = ag.Progress({"what": "顶部日期", "kind": "date", "toward": "earlier"})
        hint_at = stop_at = None
        for n, r in enumerate(PHOTOS_READINGS, 1):
            p.turn(r, True, False)
            if hint_at is None and p.hint():
                hint_at, hint = n, p.hint()
            if p.stall >= ag.STOP_AFTER:
                stop_at = n
                break
        self.assertEqual(hint_at, 5)
        self.assertIn("WRONG way", hint)
        self.assertIn("earlier", hint)
        self.assertEqual(stop_at, 9)                 # turn 8 had no reading: a new screen counts neither way (12-20)

    def test_shortcuts_circle_is_caught(self):
        """12/19 (161824): 45 actions adding and deleting the same filter. Without a progress field the program
        watches the screen: back to a screen seen before, or unchanged, is no progress."""
        if REPLAY.exists():
            rows = [json.loads(ln) for ln in (REPLAY / "20261219_161824.jsonl").read_text(encoding="utf8").splitlines()]
            steps = [r["command"] for r in rows if r.get("event") == "step"]
            self.assertEqual(steps[:len(SHORTCUT_ACTIONS)], SHORTCUT_ACTIONS)
        p = ag.Progress(None)
        conditions, seen = 2, []
        hint_at = stop_at = None
        for n, cmd in enumerate(SHORTCUT_ACTIONS, 1):
            changed = None if not seen else conditions != seen[-1]
            p.turn(None, changed, conditions in seen[:-1])
            seen.append(conditions)
            if hint_at is None and p.hint():
                hint_at = n
            if p.stall >= ag.STOP_AFTER:
                stop_at = n
                break
            if cmd.startswith("tap 添加"):
                conditions += 1
            elif cmd.startswith("tap 删除"):
                conditions = max(1, conditions - 1)
        self.assertIsNotNone(hint_at)
        self.assertLessEqual(stop_at, 15)            # the log went on for 45


class Loop(Base):
    DATES = ["2024年1月1日", "2024年2月1日", "2024年3月1日", "2024年4月1日", "2024年5月1日", "2024年6月1日",
             "2024年7月1日", "2024年8月1日", "2024年9月1日", "2024年10月1日"]

    def test_wrong_way_stops_and_notifies(self):
        dev = FakeDevice(self.tmp, self.DATES, 2)
        efforts = []

        def ask(messages, effort):
            efforts.append(effort)
            return reply({"thought": "go", "reading": dev.dates[dev.i], "actions": ["scroll down"]})
        c = card(progress={"what": "顶部日期", "toward": "earlier", "target": "2024-01-01"})
        out = self.agent(c, dev, ask).run()
        self.assertEqual(out["status"], "stalled")
        self.assertEqual(out["turns"], 7)
        self.assertIn("high", efforts)
        self.assertTrue(self.notified and "卡住" in self.notified[0])

    def test_hint_makes_it_turn_round(self):
        """With the program's hint, a model that went the wrong way turns round and finishes."""
        dev = FakeDevice(self.tmp, self.DATES, 3)

        def ask(messages, effort):
            text = messages[1]["content"][0]["text"]
            r = dev.dates[dev.i]
            if dev.i == 0:
                return reply({"thought": "at the oldest", "reading": r, "done": "到最早了"})
            way = "up" if "WRONG way" in text or ask.turned else "down"
            ask.turned = way == "up"
            return reply({"thought": "", "reading": r, "actions": [f"scroll {way}"]})
        ask.turned = False
        c = card(progress={"what": "顶部日期", "toward": "earlier"})
        out = self.agent(c, dev, ask, Checker(lambda: dev.i == 0)).run()
        self.assertEqual(out["status"], "done")
        self.assertEqual(dev.i, 0)

    def test_done_is_checked_by_the_pc(self):
        dev = FakeDevice(self.tmp, self.DATES, 2)
        prompts = []

        def ask(messages, effort):
            prompts.append(messages[1]["content"][0]["text"])
            if "PC check failed" in prompts[-1]:
                return reply({"thought": "", "actions": ["scroll up", "scroll up"]})
            return reply({"thought": "", "done": "好了"})
        checker = Checker(lambda: dev.i == 0)
        out = self.agent(card(), dev, ask, checker).run()
        self.assertEqual(out["status"], "done")
        self.assertEqual(checker.runs, 2)
        self.assertEqual(out["verify"]["why"], "核对通过")

    def test_never_done_when_check_keeps_failing(self):
        dev = FakeDevice(self.tmp, self.DATES, 2)
        out = self.agent(card(), dev, lambda m, e: reply({"done": "好了"}), Checker(lambda: False)).run()
        self.assertEqual(out["status"], "not_done")

    def test_allowed_danger_with_matching_count(self):
        dev = FakeDevice(self.tmp, self.DATES, 0, count_text="已选择 5 项", danger_at="删除")
        seq = iter([reply({"actions": ["tap 0.5 0.9"]}), reply({"done": "删了 5 张"})])
        c = card(allow={"words": ["删除"], "count": 5})
        out = self.agent(c, dev, lambda m, e: next(seq), Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        self.assertIn(("tap", ["0.5", "0.9", "--confirm"]), dev.calls)

    def test_danger_with_wrong_count_is_not_tapped(self):
        dev = FakeDevice(self.tmp, self.DATES, 0, count_text="已选择 4 项", danger_at="删除")
        c = card(allow={"words": ["删除"], "count": "verify"})
        out = self.agent(c, dev, lambda m, e: reply({"actions": ["tap 0.5 0.9"]}), Checker(lambda: True)).run()
        self.assertEqual(out["status"], "blocked")
        self.assertNotIn("--confirm", [a for _, args in dev.calls for a in args])
        self.assertIn("[4]", out["result"])

    def two_boxes(self, second_text):
        """Photos' two delete dialogs: the first (no number) leads to the second, which shows SECOND_TEXT."""
        dev = FakeDevice(self.tmp, self.DATES, 0, danger_at="删除")
        base = dev.__call__

        def call(cmd, args):
            if cmd == "tap" and "--confirm" in args:
                dev.boxes = getattr(dev, "boxes", 0) + 1
                dev.count_text = second_text
            return base(cmd, args)
        return dev, call

    def test_first_box_without_number_then_second_box_matches(self):
        dev, call = self.two_boxes("删除5个项目")
        seq = iter([reply({"actions": ["tap 0.5 0.9"]}), reply({"actions": ["tap 0.5 0.6"]}), reply({"done": "删了"})])
        c = card(app="照片", allow={"words": ["删除"], "count": 5})
        with mock.patch.object(ag.time, "sleep"):
            out = self.agent(c, call, lambda m, e: next(seq), Checker(lambda: dev.boxes == 2)).run()
        self.assertEqual(out["status"], "done", out["result"])
        self.assertEqual(dev.boxes, 2)

    def test_second_box_with_a_wrong_number_stops(self):
        dev, call = self.two_boxes("删除6个项目")
        c = card(app="照片", allow={"words": ["删除"], "count": 5})
        with mock.patch.object(ag.time, "sleep"):
            out = self.agent(c, call, lambda m, e: reply({"actions": ["tap 0.5 0.9"]}), Checker(lambda: False)).run()
        self.assertEqual(out["status"], "blocked")
        self.assertEqual(dev.boxes, 1)                                  # only the numberless first box
        self.assertIn("[6]", out["result"])

    def test_no_second_box_stops_to_check(self):
        dev, call = self.two_boxes("")
        c = card(app="照片", allow={"words": ["删除"], "count": 5})
        with mock.patch.object(ag.time, "sleep"):
            out = self.agent(c, call, lambda m, e: reply({"actions": ["tap 0.5 0.9"]}), Checker(lambda: False)).run()
        self.assertEqual(out["status"], "blocked")
        self.assertIn("可能已经删了", out["result"])

    def test_only_one_numberless_tap(self):
        x = self.agent(card(app="照片", allow={"words": ["删除"], "count": 5}), FakeDevice(self.tmp, ["x"], 0), ask=None)
        self.assertTrue(x.danger_ok("'删除 (删除)' looks like a delete")[0])
        self.assertFalse(x.danger_ok("'删除 (删除)' looks like a delete")[0])

    def test_danger_word_not_on_card(self):
        dev = FakeDevice(self.tmp, self.DATES, 0, count_text="已选择 5 项", danger_at="发送")
        c = card(allow={"words": ["删除"], "count": 5})
        out = self.agent(c, dev, lambda m, e: reply({"actions": ["tap 0.5 0.9"]})).run()
        self.assertEqual(out["status"], "blocked")

    def test_budget_and_records(self):
        dev = FakeDevice(self.tmp, self.DATES, 0)
        out = self.agent(card(budget=3), dev, lambda m, e: reply({"stuck": "看不到相簿"})).run()
        self.assertEqual(out["status"], "stuck")
        folder = Path(out["folder"])
        events = [json.loads(ln)["event"] for ln in (folder / "events.jsonl").read_text(encoding="utf8").splitlines()]
        self.assertEqual(events[0], "start")
        self.assertEqual(events[-1], "end")
        self.assertTrue((folder / "summary.md").exists())
        self.assertTrue(list((folder / "steps").glob("turn-*.jpg")))
        self.assertEqual(self.ledger.cap_for(folder.name, "vision"), budget.TASK_CAPS["vision"])   # raise ended

    def test_budget_stop(self):
        dev = FakeDevice(self.tmp, self.DATES, 0)
        r = FakeReply(ok=False, json=None, text="cap", reason="budget", cny=0.0)
        out = self.agent(card(), dev, lambda m, e: r).run()
        self.assertEqual(out["status"], "budget")


class ScriptedDevice:
    """Screens by number: every action that reaches the device shows a new screen, unless GOTO maps the action to
    a screen number (an earlier one = 'seen before'). `look` returns TEXT[screen] if given."""

    def __init__(self, tmp: Path, goto=None, text=None):
        self.tmp, self.goto, self.text = tmp, goto or {}, text or {}
        self.screen, self.next, self.n = 0, 1, 0
        self.calls: list = []

    def __call__(self, cmd, args):
        self.calls.append((cmd, list(args)))
        if cmd == "shot":
            self.n += 1
            p = self.tmp / f"s{self.n}.png"
            img = Image.new("RGB", (300, 400), (30 * self.screen % 255, 60 + 17 * self.screen % 190, 120))
            ImageDraw.Draw(img).rectangle([20 * self.screen % 260, 40, 20 * self.screen % 260 + 40, 360], fill="white")
            img.save(p)
            return {"ok": True, "result": str(p)}
        if cmd == "look":
            t = self.text.get(self.screen)
            return {"ok": True, "result": [{"text": t, "x": 0.5, "y": 0.95, "w": 0.4, "h": 0.03}] if t else []}
        if cmd in ("screen", "pause", "zoom"):
            return {"ok": True, "result": ""}
        key = " ".join([cmd, *args])
        if key in self.goto:
            self.screen = self.goto[key]
        else:
            self.screen, self.next = self.next, self.next + 1
        return {"ok": True, "result": {cmd: args}}


def scripted(*objs):
    seq = list(objs)
    asked = []

    def ask(messages, effort):
        asked.append(messages[1]["content"][0]["text"])
        return reply(seq.pop(0)) if seq else reply({"stuck": "script ended"})
    ask.asked = asked
    return ask


class Replays1220(Base):
    """The five agent runs of 12-20 on the iPhone (Photos library, select the oldest 928), reduced to what the
    program saw. Each failed for a reason the program now handles."""
    DATE = {"what": "网格顶部的年月", "kind": "date", "toward": "earlier"}
    COUNT = {"what": "底部「显示所选内容 (N)」", "kind": "number", "target": 928, "pattern": r"显示所选内容\((\d+)\)"}

    def events(self, out):
        return [json.loads(ln) for ln in (Path(out["folder"]) / "events.jsonl").read_text(encoding="utf8").splitlines()]

    def test_005810_app_switcher_is_brought_back(self):
        """Loading placeholders, then the app switcher, then a photo: 6 turns without a date -> stalled. Now a new
        screen without the reading is not a stall, and the switcher is noticed and 照片 opened by the program."""
        dev = ScriptedDevice(self.tmp)
        ask = scripted(
            {"app": "照片", "reading": "网格顶部还没显示年月（仍在图库中）", "actions": ["tap 0.1 0.04"]},
            {"app": "照片", "reading": "图库顶部年月尚未显示（画面是占位卡片）", "actions": ["swipe 0.5 0.7 0.5 0.45"]},
            {"app": "照片", "reading": "占位卡片加载中", "actions": ["tap 0.4 0.05"]},
            {"app": "App 切换器", "reading": "还在应用切换器中", "actions": ["tap 0.22 0.5"]},
            {"app": "照片", "reading": "仍在单张照片详情页", "actions": ["tap 0.045 0.095"]},
            {"app": "照片", "reading": "单张照片", "actions": ["tap 0.9 0.1"]},
            {"app": "照片", "reading": "2019年8月13日–2023年6月23日", "done": "到最早了"})
        out = self.agent(card(app="照片", progress=self.DATE), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        ev = self.events(out)
        self.assertEqual([e["app"] for e in ev if e["event"] == "away"], ["App 切换器"])
        self.assertIn(("open", ["照片"]), dev.calls[2:])            # the program, not the model, reopened it
        self.assertNotIn(("tap", ["0.22", "0.5"]), dev.calls)       # actions planned in the switcher were dropped
        self.assertIn("opened 照片 again", ask.asked[4])
        self.assertFalse([e for e in ev if e["event"] == "hint"])

    def test_010145_finding_the_way_is_not_a_stall(self):
        """'single photo view' x4, then the grid without a date: stalled after 7 turns. Now: still going (new
        screens), but going back to a screen already seen still counts as no progress."""
        dev = ScriptedDevice(self.tmp)
        views = ["single photo view"] * 4 + ["图库网格（未见日期标头）"] * 2
        ask = scripted(*[{"app": "照片", "reading": v, "actions": [f"tap 0.{i + 1} 0.2"]} for i, v in enumerate(views)],
                       {"app": "照片", "reading": "2019年8月13日", "done": "到了"})
        out = self.agent(card(app="照片", progress=self.DATE), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        p = ag.Progress(self.DATE)
        for changed, seen in [(None, False), (True, False), (True, True), (True, True), (False, False)]:
            p.turn("still looking", changed, seen)
        self.assertEqual(p.stall, 3)                                # repeat, repeat, unchanged

    def _deepseek(self, *answers):
        """Agent._ask through the real deepseek.chat with a fake API: returns (patches, bodies sent)."""
        from unittest import mock
        sent, seq = [], list(answers)

        def http(body, key, timeout):
            sent.append(dict(body))
            return seq.pop(0)
        return [mock.patch.object(ag.deepseek, "_http", http),
                mock.patch.object(ag.deepseek._budget, "read_key", lambda: "sk-test")], sent

    @staticmethod
    def api(content, finish="stop", out=300):
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1500, "completion_tokens": out}}

    def run_with(self, patches, c, dev):
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        return self.agent(c, dev, None, Checker(lambda: True)).run()

    def test_010706_thinking_gets_more_room(self):
        """Three empty replies in a row (thinking used all 2500 tokens): 'DeepSeek gave nothing usable'. Now 4000,
        and an empty cut-off reply is asked again with 8000."""
        done = json.dumps({"app": "照片", "reading": "显示所选内容 (928)", "done": "选好了"}, ensure_ascii=False)
        patches, sent = self._deepseek(self.api("", "length", 4000), self.api(done))
        out = self.run_with(patches, card(app="照片", progress=self.COUNT), ScriptedDevice(self.tmp))
        self.assertEqual(out["status"], "done")
        self.assertEqual([b["max_tokens"] for b in sent], [ag.REPLY_TOKENS, 8000])

    def test_011428_cut_off_json_is_asked_again(self):
        """Turn 7 stopped in the middle of its JSON ('bad_reply'), then two empty replies ended the run."""
        cut = '{"app": "照片", "thought": "屏幕显示三行已勾选（应为第134-136行），下方第一个未勾选格子'
        done = json.dumps({"app": "照片", "reading": "显示所选内容 (928)", "done": "选好了"}, ensure_ascii=False)
        patches, sent = self._deepseek(self.api(cut, "length", 4000), self.api(done))
        out = self.run_with(patches, card(app="照片", progress=self.COUNT), ScriptedDevice(self.tmp))
        self.assertEqual(out["status"], "done")
        self.assertEqual(len(sent), 2)

    def test_012414_taps_in_one_turn_and_running_off_to_another_app(self):
        """Six untick taps in one turn: all but the first refused ('the screen changed'). Then 闲鱼 came up twice,
        unnoticed, and 'reading: 未见底部计数（图库 9,561 个项目）' counted as moving away from 928."""
        import numpy as np
        from phone_control.service.eyes import moved_message
        diff = np.zeros((168, 240), bool)
        diff[90:95, 40:48] = True                                   # the first tap unticked the photo at (0.1, 0.53)
        diff[160:165, 100:140] = True                               # the count at the bottom changed
        self.assertIsNone(moved_message(diff, int(diff.sum()), 0.3, 0.53))      # next photo: tapped now
        menu = diff.copy()
        menu[75:100, 0:60] = True                                   # a menu opened over the spot: refused
        self.assertIsNotNone(moved_message(menu, int(menu.sum()), 0.1, 0.53))
        self.assertIsNotNone(moved_message(diff, int(diff.sum())))              # without a spot: as before
        scrolled = np.zeros((168, 240), bool)
        scrolled[20:150, :] = True
        self.assertIsNotNone(moved_message(scrolled, int(scrolled.sum()), 0.3, 0.53))

        self.assertIsNone(ag.parse_reading("未见底部计数（图库 9,561 个项目）", "number", self.COUNT["pattern"]))
        self.assertEqual(ag.parse_reading("显示所选内容 (931)", "number", self.COUNT["pattern"]), 931)

        dev = ScriptedDevice(self.tmp)
        away = {"app": "闲鱼", "reading": "显示所选内容 (931) (last known)", "actions": ["open 照片"]}
        ask = scripted({"app": "照片", "reading": "显示所选内容 (931)", "actions": ["tap 0.3 0.53"]},
                       *[away] * (ag.AWAY_LIMIT + 1))
        out = self.agent(card(app="照片", progress=self.COUNT), dev, ask).run()
        self.assertEqual(out["status"], "stuck")
        self.assertIn("闲鱼", out["result"])
        self.assertEqual(dev.calls.count(("open", ["照片"])), 1 + ag.AWAY_LIMIT)   # the start + each bring-back


class Allow1220(Base):
    def test_card_rules(self):
        ok = card(app="快捷指令", allow={"words": ["删除"], "app": "快捷指令", "names": ["待删除"]},
                  verify={"type": "album", "album": "测试", "uuids": ["A"]},
                  progress={"what": "n", "kind": "number", "pattern": r"(\d+)"}, other_apps=["照片"])
        self.assertEqual(ok["allow"]["app"], "快捷指令")
        g = {"goal": "g", "success": "s"}
        for bad, word in [({**g, "allow": {"words": ["删除"], "app": "照片"}}, "照片"),
                          ({**g, "allow": {"names": ["相簿"]}}, "不是危险词"),
                          ({**g, "verify": {"type": "album", "album": "待删除"}}, "uuids"),
                          ({**g, "progress": {"what": "n", "pattern": "("}}, "正则"),
                          ({**g, "other_apps": "照片"}, "other_apps")]:
            with self.assertRaises(ag.CardError) as e:
                ag.load_card(bad)
            self.assertIn(word, str(e.exception))
        self.assertEqual(card(allow={"names": ["待删除"]})["allow"]["names"], ["待删除"])

    def test_album_name_with_a_danger_word(self):
        """「待删除」 is an album name: opening it is no delete. Only that exact name passes, not the 删除 button."""
        dev = FakeDevice(self.tmp, ["x"], 0, danger_at="待删除 (删除)")
        x = self.agent(card(app="照片", allow={"names": ["待删除"]}), dev, ask=None)
        self.assertTrue(x.danger_ok("'待删除 (删除)' looks like a delete/pay/send action")[0])
        self.assertFalse(x.danger_ok("'删除 (删除)' looks like a delete/pay/send action")[0])
        self.assertFalse(x.danger_ok("'删除待删除 (删除)' looks like a delete/pay/send action")[0])

    def test_delete_in_shortcuts_needs_no_count(self):
        c = card(app="快捷指令", allow={"words": ["删除"], "app": "快捷指令"})
        x = self.agent(c, FakeDevice(self.tmp, ["x"], 0), ask=None)
        self.assertTrue(x.danger_ok("'删除 (删除)' looks like a delete")[0])
        x.front = "照片"                                             # the model is in 照片 now: no
        self.assertFalse(x.danger_ok("'删除 (删除)' looks like a delete")[0])
        y = self.agent(c, FakeDevice(self.tmp, ["x"], 0), ask=None)
        y.act(["open", "照片"])
        self.assertFalse(y.danger_ok("'删除 (删除)' looks like a delete")[0])
        self.assertFalse(y.danger_ok("'发送 (发送)' looks like a send")[0])

    def test_same_app(self):
        for front in ("照片", "Photos", "「照片」App", "照片（选择模式）"):
            self.assertTrue(ag.same_app(front, "照片"), front)
        for front in ("闲鱼", "switcher", "照片 app switcher", "home", "Discord"):
            self.assertFalse(ag.same_app(front, "照片"), front)


class Resume1220(Base):
    def test_resume_carries_memo_and_before(self):
        first = self.agent(card(app="照片"), FakeDevice(self.tmp, ["a"], 0), lambda m, e: reply(
            {"app": "照片", "memo": "已选 679，下一格在 137 行", "stuck": "看不清"})).run()
        self.assertEqual(ag.previous_run(Path(first["folder"]))["memo"], "已选 679，下一格在 137 行")
        ask = scripted({"app": "照片", "done": "好了"})
        self.n += 1
        folder = self.tmp / f"agent-{self.n}"
        folder.mkdir()
        out = ag.Agent(card(app="照片"), folder, FakeDevice(self.tmp, ["a"], 0), ask=ask, ledger=self.ledger,
                       resume=Path(first["folder"])).run()
        self.assertEqual(out["status"], "done")
        self.assertIn("continues an earlier run", ask.asked[0])
        self.assertIn("已选 679", ask.asked[0])

    def test_checker_keeps_the_first_runs_library(self):
        from phone_control.verify import Checker as RealChecker
        rows = [{"uuid": "A", "day": "2024-01-01", "trashed": False}]
        c = RealChecker({"type": "photos", "uuids": ["A"], "expect": "trashed"}, None, "S", self.tmp,
                        copy_db=lambda s, d: d)
        c._photos = lambda album=None: ([{"uuid": "A", "day": "2024-01-01", "trashed": True}], None)
        c.keep_before = rows
        c.start()
        self.assertEqual(c.before, rows)
        self.assertEqual(json.loads((self.tmp / "before.json").read_text(encoding="utf-8")), rows)


if __name__ == "__main__":
    unittest.main()


class Learning(Base):
    """1.1: the app's 看图要点 go into the prompt; each card leaves a draft of what it learned (never in a prompt)."""

    def test_app_notes_from_the_docs(self):
        notes = ag.app_notes("goodnotes")
        self.assertIn("分设选项", notes)
        self.assertLessEqual(len(notes.splitlines()), ag.NOTES_LINES)
        self.assertNotIn("读名字", notes)                       # only the 看图要点 section
        self.assertEqual(ag.app_notes("微信"), "")
        self.assertEqual(ag.app_notes(None), "")
        docs = self.tmp / "apps"
        docs.mkdir()
        (docs / "goodnotes.md").write_text("# G\n\n## 读名字\n\nA\n\n## 看图要点（给 DeepSeek）\n\n"
                                           + "\n".join(f"- line {i}" for i in range(60)) + "\n", encoding="utf-8")
        self.assertEqual(len(ag.app_notes("Goodnotes", docs).splitlines()), ag.NOTES_LINES)

    def test_notes_in_the_system_prompt_of_every_turn(self):
        dev = ScriptedDevice(self.tmp)
        systems = []

        def ask(messages, effort):
            systems.append(messages[0]["content"])
            return reply({"thought": "", "done": "好了"} if len(systems) > 1 else {"thought": "", "actions": ["tap 0.5 0.5"]})
        out = self.agent(card(app="Goodnotes", other_apps=["快捷指令"]), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        self.assertEqual(len(systems), 2)
        self.assertEqual(systems[0], systems[1])                 # the same text every turn: cached by DeepSeek
        self.assertIn("APP NOTES: Goodnotes", systems[0])
        self.assertIn("APP NOTES: 快捷指令", systems[0])
        self.assertIn("贴到上方", systems[0])
        plain = []
        self.agent(card(app="微信"), ScriptedDevice(self.tmp), lambda m, e: plain.append(m[0]["content"]) or
                   reply({"done": "好了"}), Checker(lambda: True)).run()
        self.assertEqual(plain[0], ag.SYSTEM)

    def test_learned_draft_written_at_the_end(self):
        dev = ScriptedDevice(self.tmp)
        seq = scripted({"thought": "", "actions": ["tap 0.5 0.5", "frobnicate"]}, {"thought": "", "done": "好了"},
                       {"thought": "", "done": "真的好了"})
        n = iter([False, True])
        learned = self.tmp / "learned"
        a = ag.Agent(card(app="Goodnotes"), self.tmp / "job-ab12", dev, ask=seq, checker=Checker(lambda: next(n)),
                     ledger=self.ledger, learned=learned)
        (self.tmp / "job-ab12").mkdir(exist_ok=True)
        out = a.run()
        self.assertEqual(out["status"], "done")
        drafts = list(learned.glob("Goodnotes-*-ab12.md"))
        self.assertEqual(len(drafts), 1)
        text = drafts[0].read_text(encoding="utf8")
        self.assertIn("✓ tap 0.5 0.5", text)
        self.assertIn("✗ frobnicate", text)
        self.assertIn("PC check failed", text)
        self.assertIn("核对通过", text)
        # without a folder for drafts nothing is written
        self.agent(card(app="Goodnotes"), ScriptedDevice(self.tmp), lambda m, e: reply({"done": "好了"}),
                   Checker(lambda: True)).run()
        self.assertEqual(len(list(learned.glob("*.md"))), 1)


class Checks1220(Base):
    """1.2: the two GoodNotes failures of 12-20 that a PC check now ends right."""
    V = {"type": "goodnotes", "folder": "文稿", "has": ["文件夹 21-127"], "lacks": ["12-127"]}

    def test_rename_field_open_is_not_stopped(self):
        """151939: tapping the rename field changes nothing visible; turn 10 was about to type when 6 turns without
        progress stopped it. A card with a check gets more room; the check runs by itself when it stalls."""
        dev = ScriptedDevice(self.tmp, goto={"tap 0.7 0.489": 0, "long-press 0.25 0.897": 0, "tap 0.908 0.897": 0})
        renamed = []
        same = [{"thought": "", "actions": ["long-press 0.25 0.897"]}] * 3 + [{"thought": "", "actions": ["tap 0.908 0.897"]},
                {"thought": "", "actions": ["tap 0.7 0.489"]}, {"thought": "", "actions": ["tap 0.7 0.489"]}]
        ask = scripted(*same, {"thought": "field open", "actions": ["clear", "type 21-127", "key enter"]},
                       {"thought": "", "done": "改好了"})
        dev_call = dev.__call__

        def phone(cmd, args):
            if cmd == "key":
                renamed.append(True)
            return dev_call(cmd, args)
        checker = Checker(lambda: bool(renamed))
        out = self.agent(card(app="Goodnotes", verify=self.V), phone, ask, checker).run()
        self.assertEqual(out["status"], "done", out)
        self.assertGreater(checker.runs, 1)                 # it also checked by itself while stalled (and failed)

    def test_done_but_still_looking_ends_done(self):
        """140804: the work was done, the model kept scrolling round and ran out of steps."""
        dev = ScriptedDevice(self.tmp)
        ask = lambda m, e: reply({"thought": "再找找", "actions": ["scroll down"]})  # noqa: E731
        c = card(app="Goodnotes", verify=self.V, max_steps=8)
        checker = Checker(lambda: True)
        out = self.agent(c, dev, ask, checker).run()
        self.assertEqual(out["status"], "done")
        self.assertIn("电脑核对已通过", out["result"])

    def test_stalled_and_check_passes_ends_done(self):
        dev = ScriptedDevice(self.tmp, goto={"tap 0.5 0.5": 0})
        ask = lambda m, e: reply({"thought": "", "actions": ["tap 0.5 0.5"]})  # noqa: E731
        checker = Checker(lambda: checker.runs >= 1)        # passes the first time the PC looks
        out = self.agent(card(app="Goodnotes", verify=self.V), dev, ask, checker).run()
        self.assertEqual(out["status"], "done")
        self.assertLessEqual(out["turns"], 4)

    def test_going_in_and_out_is_caught_when_out(self):
        """12-20 speed test card 2: done, then opened the new folder and came back, again and again. The check
        (which wants the top level on screen) must run on every stalled turn, not only every other one."""
        dev = ScriptedDevice(self.tmp, goto={"tap 0.09 0.37": 1, "tap 0.076 0.071": 0})
        acts = iter(["tap 0.09 0.37", "tap 0.076 0.071"] * 20)
        ask = lambda m, e: reply({"thought": "", "actions": [next(acts)]})  # noqa: E731
        seen = []

        class Top(Checker):
            def run(self):
                seen.append(dev.screen)
                return super().run()
        checker = Top(lambda: dev.screen == 0)
        out = self.agent(card(app="Goodnotes", verify=self.V), dev, ask, checker).run()
        self.assertEqual(out["status"], "done", out["result"])
        self.assertEqual(seen[-1], 0)
        photos = self.agent(card(verify={"type": "photos"}), ScriptedDevice(self.tmp, goto={"tap 0.5 0.5": 0}),
                            lambda m, e: reply({"thought": "", "actions": ["tap 0.5 0.5"]}), Checker(lambda: False))
        photos.run()
        self.assertLess(photos.checker.runs, photos.turns - 3)   # the slow photo check: every other turn

    def test_zooming_is_not_a_stall(self):
        """12-20 speed test: four zooms in a row before the last tap counted as 4 turns without progress."""
        dev = ScriptedDevice(self.tmp)
        ask = scripted(*[{"thought": "", "actions": ["zoom 0 0 0.5 0.5"]}] * 8, {"thought": "", "done": "好了"})
        out = self.agent(card(), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")

    def test_without_a_check_the_old_limit(self):
        dev = ScriptedDevice(self.tmp, goto={"tap 0.5 0.5": 0})
        out = self.agent(card(), dev, lambda m, e: reply({"thought": "", "actions": ["tap 0.5 0.5"]}),
                         Checker(lambda: True)).run()
        self.assertEqual(out["status"], "stalled")
        self.assertEqual(out["turns"], ag.STOP_AFTER + 1)


class SelectByName(Base):
    """1.3: `select NAME ..` (the service ticks by name and reads it back) only where names are trusted."""

    def test_select_only_in_trusted_apps(self):
        gn = self.agent(card(app="Goodnotes"), ScriptedDevice(self.tmp), lambda m, e: None)
        argv, why = gn.check('select "midterm 3" hw8')
        self.assertEqual(argv, ["select", "midterm 3", "hw8"])
        self.assertIsNone(gn.check("select")[0])
        ph = self.agent(card(app="照片"), ScriptedDevice(self.tmp), lambda m, e: None)
        self.assertIn("not reliable", ph.check("select A B")[1])

    def test_select_runs_and_ends_the_batch_and_is_offered(self):
        dev = ScriptedDevice(self.tmp)
        ask = scripted({"thought": "", "actions": ['select 测速1 "midterm 3"', "tap 0.5 0.5"]}, {"thought": "", "done": "选好了"})
        out = self.agent(card(app="Goodnotes"), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        acts = [c for c in dev.calls if c[0] not in ("shot", "look", "open")]
        self.assertEqual(acts, [("select", ["测速1", "midterm 3"])])     # the batch stops after it: look again
        self.assertIn("select NAME NAME", ask.asked[0])


class LessWaiting(Base):
    """1.4: a zoom-only turn reuses the screen (only the zoom is taken); every turn says where its time went."""

    def test_zoom_reuses_the_screen(self):
        dev = ScriptedDevice(self.tmp)
        ask = scripted({"thought": "", "actions": ["zoom 0 0 0.5 0.5"]}, {"thought": "", "done": "好了"})
        out = self.agent(card(), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(out["status"], "done")
        shots = [a for c, a in dev.calls if c == "shot"]
        self.assertEqual(shots, [["--still", "--ticks"], ["--region", "0", "0", "0.5", "0.5", "--ticks"]])
        self.assertIn("ZOOM of 0 0 0.5 0.5 follows", ask.asked[1])

    def test_timing_recorded(self):
        dev = ScriptedDevice(self.tmp)
        ask = scripted({"thought": "", "actions": ["tap 0.5 0.5"]}, {"thought": "", "done": "好了"})
        out = self.agent(card(), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(set(out["timing"]), {"screen", "ocr", "model", "act"})
        events = [json.loads(ln) for ln in (Path(out["folder"]) / "events.jsonl").read_text(encoding="utf8").splitlines()]
        turns = [e for e in events if e["event"] == "turn"]
        self.assertTrue(all(set(e["secs"]) == {"screen", "ocr", "model", "act"} for e in turns))
        self.assertIn("用时分段", (Path(out["folder"]) / "summary.md").read_text(encoding="utf8"))

    def test_hard_thinking_only_when_really_stuck(self):
        dev = ScriptedDevice(self.tmp, goto={"tap 0.5 0.5": 0})
        efforts = []

        def ask(messages, effort):
            efforts.append(effort)
            return reply({"thought": "", "actions": ["tap 0.5 0.5"]})
        self.agent(card(), dev, ask, Checker(lambda: True)).run()
        self.assertEqual(efforts[:ag.HARD_AFTER + 1], ["low"] * (ag.HARD_AFTER + 1))
        self.assertIn("high", efforts)


class WaitForJob(Base):
    """1.5: `phone agent start --wait` returns when the job has ended, with its result."""

    def test_wait_returns_the_end(self):
        dev = ScriptedDevice(self.tmp)
        out = self.agent(card(), dev, scripted({"thought": "", "done": "好了"}), Checker(lambda: True)).run()
        folder = Path(out["folder"])
        polls = iter([True, True, False])
        slept = []
        got = ag.wait_job(folder, alive=lambda f: next(polls), sleep=slept.append)
        self.assertEqual(len(slept), 2)
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["turns"], 1)
        self.assertIn("timing", got)

    def test_wait_without_an_end(self):
        empty = self.tmp / "agent-x"
        empty.mkdir()
        got = ag.wait_job(empty, alive=lambda f: False)
        self.assertFalse(got["done"])
        self.assertIn("没有结果", got["result"])
