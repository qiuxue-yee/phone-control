"""Protocol regression only. No client, network, credentials or real questions."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from codex_session import AppServer, CodexDelivery, WriterBusy
from session import Log, Outbox


class Interactive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.packet = self.root / "test"
        self.packet.mkdir()
        (self.packet / "study.png").write_bytes(b"abc")
        (self.packet / "study-001.png").write_bytes(b"def")
        (self.packet / "prompt.txt").write_text("question")
        self.ident = str(uuid4())
        self.pending = []
        self.client_key = None
        self.defer = self.foreign = False
        self.calls = []
        self.stages = []
        self.status = "completed"
        self.resumed = self.ident
        self.archived = self.corrupt = self.busy = self.changed = False
        self.active = True
        self.owner = ("one", "work", "plan")
        self.turn = "before"
        self.items = []
        self.factory = Mock(side_effect=self.server)
        mock = patch("codex_session.AppServer", self.factory)
        self.server_type = AppServer
        mock.start()
        self.addCleanup(mock.stop)
        self.delivery = CodexDelivery("test", self.root)
        self.addCleanup(self.delivery.close)

    def server(self, *_):
        server = object.__new__(self.server_type)
        server.root = self.root
        server.thread = None
        server.close = Mock()
        server.owner = self.owner
        server.account = lambda: self.owner
        server.call = self.call
        server.next_event = Mock(side_effect=[
            {"method": "item/completed", "params": {"threadId": self.ident, "turnId": "after",
                "item": {"type": "agentMessage", "text": "ok"}}},
            {"method": "turn/completed", "params": {"threadId": self.ident,
                "turn": {"id": "after", "status": "completed"}}},
        ])
        return server

    def call(self, method, params, ok=lambda: True, timeout=20):
        self.assertTrue(ok())
        self.calls.append(method)
        if method == "thread/start":
            self.assertEqual(params["sandbox"], "read-only")
            return {"thread": {"id": self.ident}}
        if method == "thread/list":
            self.assertEqual(params, {"includedThreadIds": [self.ident], "limit": 1,
                                      "currentAccountOnly": True, "archived": False})
            return {"data": [] if self.archived else [{"id": self.ident}]}
        self.assertEqual(params["threadId"], self.ident)
        if method == "thread/queue/list":
            return {"data": self.pending}
        if method == "thread/queue/add":
            entry = {**params, "id": "own"}
            self.client_key = "other" if self.foreign else params["clientUserMessageId"]
            self.items = params["input"]
            if self.defer:
                self.pending = [dict(entry, id="not-ours"), entry]
            else:
                self.turn = "after"
            return {"queuedSubmission": entry}
        if method == "thread/queue/delete":
            self.assertEqual(params["queuedSubmissionId"], "own")
            self.pending.pop()
            return {"deleted": True}
        if method == "thread/turns/list":
            self.assertEqual(params["limit"], 1)
            return {"data": [{"id": self.turn, "status": self.status, "items": [
                {"type": "userMessage", "clientId": self.client_key, "content": self.items},
                {"type": "agentMessage", "text": "answer"}]}]}
        if method == "thread/resume":
            if self.busy:
                raise WriterBusy()
            if self.changed:
                self.turn = "concurrent"
            return {"thread": {"id": self.resumed, "status": {"type": "idle"}}}
        self.assertEqual(method, "turn/start")
        self.turn = "after"
        self.items = params["input"][1:] if self.corrupt else params["input"]
        return {"turn": {"id": self.turn}}

    def send(self, trace=None):
        return self.delivery.send(self.packet, lambda: self.active, trace or self.stages.append)

    def test_reopen_after_followup(self):
        self.assertTrue(self.send())
        self.assertEqual(self.items, [
            {"type": "image", "url": "data:image/png;base64,YWJj"},
            {"type": "image", "url": "data:image/png;base64,ZGVm"},
            {"type": "text", "text": "question"}])
        self.assertIsNone(self.delivery.server)
        self.turn = "desktop-followup"
        self.packet = self.packet.rename(self.root / "second")
        (self.packet / "attempt").unlink()
        self.assertTrue(self.send())
        self.assertEqual(self.calls.count("thread/start"), 1)
        self.assertEqual(self.calls.count("thread/resume"), 1)
        self.assertEqual(self.stages.count("readback"), 2)
        self.assertFalse(self.send())
        self.assertEqual(self.calls.count("turn/start"), 2)

    def test_missing_attachment_is_uncertain(self):
        self.corrupt = True
        self.assertFalse(self.send())
        self.assertNotIn("readback", self.stages)
        self.assertFalse(self.send())
        self.assertEqual(self.calls.count("turn/start"), 1)

    def test_changed_account(self):
        self.owner = ("two", "work", "plan")
        with self.assertRaises(RuntimeError):
            self.send()
        self.assertFalse(self.calls)

    def test_invalid_resume(self):
        for name, value in (("archived", True), ("resumed", str(uuid4())), ("changed", True),
                            ("status", "failed")):
            with self.subTest(name):
                self.delivery = CodexDelivery("test", self.root)
                self.delivery.thread = self.ident
                old = getattr(self, name)
                setattr(self, name, value)
                with self.assertRaises(RuntimeError):
                    self.send()
                setattr(self, name, old)
                self.assertNotIn("turn/start", self.calls)

    def test_pause_while_busy(self):
        self.delivery.thread = self.ident
        self.busy = True
        self.pending = [{"id": "existing"}]
        def pause(stage):
            self.assertEqual(stage, "busy")
            self.assertTrue((self.root / "waiting").exists())
            self.active = False
        self.assertIsNone(self.send(pause))
        self.assertFalse((self.packet / "attempt").exists())
        self.assertFalse((self.root / "waiting").exists())
        self.assertNotIn("thread/resume", self.calls)
        self.assertNotIn("thread/queue/add", self.calls)
        self.active = True
        self.pending.clear()
        self.assertTrue(self.send())

    def test_native_desktop_queue(self):
        self.delivery.thread = self.ident
        self.busy = True
        self.assertTrue(self.send())
        self.assertEqual(self.stages, ["attach", "submit", "desktop_queue", "answer_observed", "readback"])
        self.assertNotIn("turn/start", self.calls)
        self.assertEqual(self.calls.count("thread/queue/add"), 1)

    def test_foreign_reply_same_payload(self):
        self.delivery.thread = self.ident
        self.busy = self.foreign = True
        self.assertFalse(self.send())
        self.assertFalse(self.send())
        self.assertNotIn("readback", self.stages)
        self.assertEqual(self.calls.count("thread/queue/add"), 1)

    def test_cancel_own_queued_item(self):
        self.delivery.thread = self.ident
        self.busy = self.defer = True
        def pause(stage):
            if stage == "desktop_queue":
                self.active = False
        self.assertFalse(self.send(pause))
        self.assertEqual([i["id"] for i in self.pending], ["not-ours"])
