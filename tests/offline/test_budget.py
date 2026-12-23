"""The DeepSeek cost ledger across processes (phase 5, C): reserve before sending, under one lock, settle once by
id. Temporary ledgers, fake HTTP, process barriers; the real ledger and the API are never touched."""
import json
import multiprocessing as mp
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from phone_control import budget, vision  # noqa: E402
from phone_control.frame import Frame  # noqa: E402


def _ledger(path, cap=10.0, task_cap=0.5, entries=None, vision_cap=None):
    d = {"version": 2, "day_cap_cny": cap, "task_caps": {"vision": vision_cap or task_cap, "text": task_cap},
         "allowed": {}, "entries": [{"day": budget.day(), **e} for e in (entries or [])]}
    Path(path).write_text(json.dumps(d), encoding="utf-8")


OLD = [{"t": "20:53:04", "purpose": "vision.locate", "task": "old", "model": "deepseek-flash", "ok": True,
        "error": None, "in_tok": 704, "hit": 0, "out": 17, "ms": 959, "cny": 0.0017}]


def _locate_in_process(path, barrier, sent_file, worst):
    """A separate program: one vision.locate against the shared ledger, fake HTTP that records each send."""
    from PIL import Image
    from phone_control import budget as b, vision as v
    f = Frame.from_image(Image.new("RGB", (64, 48), (9, 9, 9)))

    def post(body, key, timeout):
        with open(sent_file, "a") as fh:
            fh.write(f"{os.getpid()}\n")
        import time
        time.sleep(0.5)                       # the request takes a while: the other process meets the reservation
        return {"choices": [{"message": {"content": '{"found": false}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 5}}
    barrier.wait(10)
    r = v.locate(f, "x", key=lambda: "k", usage=b.Ledger(Path(path)), post=post, task="t")
    return r.reason


def _worker(args):
    return _locate_in_process(*args)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "usage.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_processes_only_one_fits(self):
        worst = vision.worst_cny("x")
        _ledger(self.path, cap=0.0017 + worst * 1.5, entries=list(OLD))       # room for one request only
        sent = Path(self.tmp.name) / "sent.txt"
        ctx = mp.get_context("spawn")
        with ctx.Manager() as m:
            barrier = m.Barrier(2)
            with ctx.Pool(2) as pool:
                reasons = pool.map(_worker, [(str(self.path), barrier, str(sent), worst)] * 2)
        self.assertEqual(sorted(reasons, key=str), sorted(["not_found", "budget"], key=str))
        self.assertEqual(len(sent.read_text().split()), 1)                    # only one request went out
        d = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in d["entries"][0].items() if k != "day"}, OLD[0])                             # old entries untouched
        new = d["entries"][1:]
        self.assertEqual([(e["status"], e["task"]) for e in new], [("settled", "t")])
        self.assertLessEqual(sum(e["cny"] for e in d["entries"]), d["day_cap_cny"])

    def test_reverse_completion_and_settle_once(self):
        _ledger(self.path)
        L = budget.Ledger(self.path)
        a = L.reserve("t", 0.01, purpose="vision.locate")
        b = L.reserve("t", 0.01, purpose="vision.locate")
        self.assertAlmostEqual(L.spent, 0.02)
        self.assertTrue(L.settle(b, 0.002, in_tok=10))                       # the later one finishes first
        self.assertTrue(L.settle(a, 0.003, in_tok=10))
        self.assertFalse(L.settle(a, 0.009))                                  # a second settle changes nothing
        self.assertAlmostEqual(L.spent, 0.005)
        self.assertEqual(L.requests("t"), 2)

    def test_cancel_before_send_releases_unknown_keeps_worst_late_usage_replaces(self):
        _ledger(self.path)
        L = budget.Ledger(self.path)
        r1 = L.reserve("t", 0.01)
        self.assertTrue(L.release(r1))
        self.assertAlmostEqual(L.spent, 0.0)
        r2 = L.reserve("t", 0.01)
        self.assertTrue(L.unknown(r2, "network"))                             # timed out: billing unknown
        self.assertAlmostEqual(L.spent, 0.01)
        self.assertFalse(L.release(r2))                                       # sent: can no longer be released
        self.assertTrue(L.settle(r2, 0.004))                                  # late usage replaces the estimate
        self.assertFalse(L.settle(r2, 0.001))
        self.assertAlmostEqual(L.spent, 0.004)

    def test_caps_by_kind_raise_for_one_task_and_old_days(self):
        _ledger(self.path, cap=10.0, task_cap=0.5, vision_cap=2.0)
        L = budget.Ledger(self.path)
        L.reserve("pics", 1.5, kind="vision")                                 # a picture task may spend ¥2
        with self.assertRaises(budget.BudgetError):
            L.reserve("words", 0.6, kind="text")                              # a text task ¥0.5
        L.allow("words", 1.0)                                                 # the user said: this once, ¥1
        L.reserve("words", 0.6, kind="text")
        L.done("words")                                                       # task over: back to ¥0.5
        with self.assertRaises(budget.BudgetError):
            L.reserve("words", 0.1, kind="text")
        s = L.summary()
        self.assertAlmostEqual(s["spent_today_cny"], 2.1)
        self.assertEqual(s["tasks"]["pics"]["requests"], 1)
        # yesterday's spending does not count against today's cap
        d = json.loads(self.path.read_text(encoding="utf-8"))
        for e in d["entries"]:
            e["day"] = "2000-01-01"
        self.path.write_text(json.dumps(d), encoding="utf-8")
        self.assertEqual(budget.Ledger(self.path).spent, 0.0)

    def test_old_round_file_is_read(self):
        old = {"round": "round-x", "cap_cny": 2.0, "task_cap_cny": 0.5, "entries": list(OLD)}
        self.path.write_text(json.dumps(old), encoding="utf-8")
        L = budget.Ledger(self.path)
        self.assertEqual(L.spent, 0.0)                                        # the old round is not today
        L.reserve("new", 0.01)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)

    def test_task_and_round_caps_count_reservations(self):
        _ledger(self.path, cap=0.03, task_cap=0.015)
        L = budget.Ledger(self.path)
        L.reserve("a", 0.01)
        with self.assertRaises(budget.BudgetError):
            L.reserve("a", 0.01)                                              # task cap with the pending one
        L.reserve("b", 0.01)
        with self.assertRaises(budget.BudgetError):
            L.reserve("c", 0.015)                                             # round cap

    def test_write_failure_sends_nothing(self):
        _ledger(self.path)
        L = budget.Ledger(self.path)
        calls = []
        orig = budget.atomic_write

        def broken(*a, **k):
            raise PermissionError("disk")
        budget.atomic_write = broken
        try:
            f = Frame.from_image(__import__("PIL.Image", fromlist=["Image"]).new("RGB", (32, 32)))
            r = vision.locate(f, "x", key=lambda: "k", usage=L, post=lambda *a: calls.append(1))
        finally:
            budget.atomic_write = orig
        self.assertEqual((r.reason, calls), ("ledger", []))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["entries"], [])

    def test_cancel_before_sending_in_locate(self):
        _ledger(self.path)
        ev = threading.Event()
        ev.set()
        f = Frame.from_image(__import__("PIL.Image", fromlist=["Image"]).new("RGB", (32, 32)))
        calls = []
        r = vision.locate(f, "x", key=lambda: "k", usage=budget.Ledger(self.path), post=lambda *a: calls.append(1),
                          cancel=ev)
        self.assertEqual((r.reason, calls), ("cancelled", []))
        self.assertEqual(budget.Ledger(self.path).spent, 0.0)

    def test_network_failure_keeps_the_worst_case(self):
        _ledger(self.path)

        def post(*a):
            raise TimeoutError("slow")
        f = Frame.from_image(__import__("PIL.Image", fromlist=["Image"]).new("RGB", (32, 32)))
        L = budget.Ledger(self.path)
        r = vision.locate(f, "x", key=lambda: "k", usage=L, post=post)
        self.assertEqual(r.reason, "network")
        e = L.pending()
        self.assertEqual([x["status"] for x in e], ["unknown"])
        self.assertAlmostEqual(e[0]["cny"], round(vision.worst_cny("x"), 6))

    def test_dead_process_leaves_its_reservation(self):
        _ledger(self.path)
        ctx = mp.get_context("spawn")
        p = ctx.Process(target=_reserve_and_die, args=(str(self.path),))
        p.start()
        p.join(30)
        L = budget.Ledger(self.path)
        self.assertEqual([e["status"] for e in L.pending()], ["reserved"])    # kept, counted, never cleared
        self.assertAlmostEqual(L.spent, 0.01)
        L.reserve("t2", 0.01)                                                 # the lock was released by the OS
        self.assertAlmostEqual(L.spent, 0.02)


def _reserve_and_die(path):
    from phone_control import budget as b
    b.Ledger(Path(path)).reserve("t", 0.01)
    os._exit(3)                                                               # dies before sending / settling


if __name__ == "__main__":
    unittest.main()
