"""The one DeepSeek client (phone_control.deepseek): caps checked before sending, every try reserved and settled in
the one ledger, retries on server trouble, nothing secret in the ledger. Fake HTTP and a temporary ledger only."""
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from phone_control import budget, deepseek  # noqa: E402

OK = {"choices": [{"message": {"content": '{"done": "ok"}'}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "prompt_cache_hit_tokens": 200}}


class Chat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "usage.json"
        self.ledger = budget.Ledger(self.path)
        self.sent = []

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, *replies):
        replies = list(replies)

        def go(body, key, timeout):
            self.sent.append(dict(body))
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return go

    def ask(self, post, **kw):
        msgs = kw.pop("messages", [{"role": "user", "content": [{"type": "text", "text": "秘密提示"},
                                                                deepseek.image_part(Image.new("RGB", (40, 30)))]}])
        kw.setdefault("task", "t1")
        return deepseek.chat(msgs, key=lambda: "sk-test", post=post, ledger=self.ledger, **kw)

    def test_answer_is_settled_and_nothing_secret_is_kept(self):
        r = self.ask(self.post(OK), kind="vision", effort="high")
        self.assertTrue(r.ok)
        self.assertEqual(r.json, {"done": "ok"})
        self.assertEqual(self.sent[0]["reasoning_effort"], "high")
        self.assertEqual(self.sent[0]["response_format"], {"type": "json_object"})
        text = self.path.read_text(encoding="utf-8")
        for secret in ("sk-test", "秘密提示", "base64", '{\\"done'):
            self.assertNotIn(secret, text)
        e = json.loads(text)["entries"][0]
        self.assertEqual((e["status"], e["kind"], e["task"]), ("settled", "vision", "t1"))
        self.assertAlmostEqual(e["cny"], budget.cost(OK["usage"]), places=6)

    def test_no_key_sends_nothing(self):
        r = deepseek.chat([{"role": "user", "content": "x"}], task="t", key=lambda: None, post=self.post(OK),
                          ledger=self.ledger)
        self.assertEqual(r.reason, "no_key")
        self.assertEqual(self.sent, [])

    def test_caps_stop_before_sending_and_allow_raises_one_task(self):
        msgs = [{"role": "user", "content": "x" * 400000}]           # worst case ~¥0.88: over the ¥0.5 text cap
        r = self.ask(self.post(OK), messages=msgs, kind="text")
        self.assertEqual(r.reason, "budget")
        self.assertEqual(self.sent, [])
        self.ledger.allow("t1", 1.0)
        self.assertTrue(self.ask(self.post(OK), messages=msgs, kind="text").ok)
        self.ledger.done("t1")
        self.assertEqual(self.ledger.cap_for("t1", "text"), 0.5)

    def test_server_errors_are_retried_each_try_booked(self):
        err = urllib.error.HTTPError(deepseek.API, 503, "busy", {}, None)
        empty = {"choices": [{"message": {"content": ""}}], "usage": {"prompt_tokens": 10, "completion_tokens": 0}}
        orig = deepseek.time.sleep
        deepseek.time.sleep = lambda s: None
        try:
            r = self.ask(self.post(err, empty, OK))
        finally:
            deepseek.time.sleep = orig
        self.assertTrue(r.ok)
        self.assertEqual(len(self.sent), 3)
        st = [e["status"] for e in json.loads(self.path.read_text(encoding="utf-8"))["entries"]]
        self.assertEqual(st, ["unknown", "settled", "settled"])     # the 503 keeps its worst case

    def test_thinking_cut_off_is_retried_with_more_room(self):
        cut = {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 2500}}
        r = self.ask(self.post(cut, cut, OK), max_tokens=2500)
        self.assertTrue(r.ok)
        self.assertEqual([b["max_tokens"] for b in self.sent], [2500, 5000, 8000])

    def test_bad_json_is_a_bad_reply(self):
        bad = {"choices": [{"message": {"content": "left top"}}], "usage": {"prompt_tokens": 10}}
        self.assertEqual(self.ask(self.post(bad)).reason, "bad_reply")
        self.assertEqual(len(self.sent), 1)                       # not cut off: asking again would not help

    def test_json_cut_off_is_retried_with_more_room(self):
        """12-20 (agent-011428 turn 7): the JSON stopped mid-way at the length limit -> bad_reply, a wasted turn."""
        cut = {"choices": [{"message": {"content": '{"thought": "三行已勾选'}, "finish_reason": "length"}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 4000}}
        r = self.ask(self.post(cut, OK), max_tokens=4000)
        self.assertTrue(r.ok)
        self.assertEqual([b["max_tokens"] for b in self.sent], [4000, 8000])
        r = self.ask(self.post(cut, cut, cut), max_tokens=4000)
        self.assertEqual(r.reason, "bad_reply")                   # gives up after the retries, each one booked
        self.assertGreater(r.cny, 0)


if __name__ == "__main__":
    unittest.main()
