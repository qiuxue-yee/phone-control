"""The phone client (local sockets only, no device): a slow answer is 'still running', never 'service gone'; each
device has its own pair of ports (registry, lock, the same device keeps its pair); a command goes to the right
device's service, never by guess; stopping one device's service leaves the other running; a dead link is restarted
and the command sent again only when nothing had been sent; the thin client finds the right port."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from phone_control import _server  # noqa: E402
from phone_control.service import client as phone  # noqa: E402

IPHONE = "00008000-1111111111111111"
IPAD = "00008000-2222222222222222"


class StateDir(unittest.TestCase):
    """Each test gets its own registry folder."""

    def setUp(self):
        self._old_state = os.environ.get("PHONE_STATE_DIR")
        self.state = tempfile.mkdtemp(prefix="phone-client-")
        os.environ["PHONE_STATE_DIR"] = self.state

    def tearDown(self):
        if self._old_state is None:
            os.environ.pop("PHONE_STATE_DIR", None)
        else:
            os.environ["PHONE_STATE_DIR"] = self._old_state


class FakeService:
    """A stand-in phone service on a free port: answers each request with BEHAVIOUR(req) (a dict, or None to close
    the connection without an answer) and records the requests."""

    def __init__(self, behaviour):
        self.behaviour, self.reqs = behaviour, []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.closed = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.closed:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c:
                data = b""
                while not data.endswith(b"\n"):
                    chunk = c.recv(1 << 16)
                    if not chunk:
                        break
                    data += chunk
                req = json.loads(data.decode())
                self.reqs.append(req)
                out = self.behaviour(req)
                if out is not None:
                    c.sendall((json.dumps(out) + "\n").encode())

    def close(self):
        self.closed = True
        self.srv.close()


def register(serial, port, kind, pid=1234):
    devs = _server.read_registry()
    devs[serial] = {"serve_port": port, "stream_port": port + 1, "kind": kind, "pid": pid,
                    "tag": _server.device_tag(serial, kind)}
    _server._write_registry(devs)


class Client(unittest.TestCase):
    def serve(self, behaviour):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def run():
            c, _ = srv.accept()
            c.recv(1 << 16)
            behaviour(c)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return srv, port, t

    def test_slow_answer_is_still_running(self):
        done = threading.Event()
        srv, port, t = self.serve(lambda c: (done.wait(3), c.close()))
        try:
            with self.assertRaises(phone.StillRunning):
                phone._send("status", [], timeout=0.5, port=port)
        finally:
            done.set()
            srv.close()

    def test_closed_connection_is_service_gone(self):
        srv, port, t = self.serve(lambda c: c.close())
        try:
            with self.assertRaises(phone.ServiceGone):
                phone._send("status", [], timeout=2, port=port)
        finally:
            srv.close()

    def test_commands_wait_five_minutes(self):
        self.assertEqual(phone.client_timeout("tap", ["x"]), 300)

    def test_read_only_commands(self):
        self.assertTrue(phone.read_only("look", []))
        self.assertTrue(phone.read_only("live", ["shot"]))
        self.assertTrue(phone.read_only("live", ["locate", "x"]))
        self.assertFalse(phone.read_only("live", ["locate", "x", "--tap"]))
        self.assertFalse(phone.read_only("tap", ["0.5", "0.5"]))
        self.assertFalse(phone.read_only("clipboard", ["text"]))


class Registry(StateDir):
    def test_first_device_keeps_the_old_ports_next_ones_follow(self):
        with mock.patch.object(_server, "_port_free", lambda p: True):
            self.assertEqual(_server.device_ports(IPHONE, "iphone"), (8765, 8766))
            self.assertEqual(_server.device_ports(IPAD, "ipad"), (8775, 8776))
            self.assertEqual(_server.device_ports(IPHONE), (8765, 8766))        # the same device keeps its pair
        e = _server.read_registry()[IPAD]
        self.assertEqual(e["kind"], "ipad")
        self.assertNotIn(IPAD, json.dumps(e))                                   # the tag does not show the serial

    def test_ports_another_program_holds_are_skipped(self):
        with mock.patch.object(_server, "_port_free", lambda p: p not in (8766,)), \
                mock.patch.object(_server, "_held_for", lambda p, s: False):
            self.assertEqual(_server.device_ports(IPAD, "ipad"), (8775, 8776))

    def test_parallel_allocation_never_hands_out_a_pair_twice(self):
        serials = [f"00008000-{i:016d}" for i in range(8)]
        got, errors = {}, []

        def one(s):
            try:
                got[s] = _server.device_ports(s, "iphone")
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        with mock.patch.object(_server, "_port_free", lambda p: True):
            ts = [threading.Thread(target=one, args=(s,)) for s in serials]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(len(set(got.values())), len(serials))
        self.assertEqual(set(_server.read_registry()), set(serials))

    def test_find_serial_by_its_end(self):
        register(IPHONE, 8765, "iphone")
        register("00008000-3333333333331111", 8775, "iphone")
        self.assertEqual(_server.find_serial(IPHONE.replace("-", "")), IPHONE)
        self.assertEqual(_server.find_serial("33331111"), "00008000-3333333333331111")
        self.assertIsNone(_server.find_serial("1111"))                         # two end with it: no guess

    def test_update_leaves_a_newer_service_alone(self):
        register(IPHONE, 8765, "iphone", pid=10)
        _server.registry_update(IPHONE, _if_pid=9, pid=None)
        self.assertEqual(_server.read_registry()[IPHONE]["pid"], 10)
        _server.registry_update(IPHONE, _if_pid=10, pid=None)
        self.assertIsNone(_server.read_registry()[IPHONE]["pid"])

    def test_logs_per_device_newest_five(self):
        register(IPHONE, 8765, "iphone")
        register(IPAD, 8775, "ipad")
        made = []
        for i in range(7):
            f = _server.new_log("service", IPHONE)
            f.write_text(str(i))
            made.append(f)
        other = _server.new_log("service", IPAD)
        other.write_text("x")
        tag = _server.read_registry()[IPHONE]["tag"]
        left = sorted(Path(self.state).glob(f"service-{tag}-*.log"))
        self.assertEqual(len(left), 5)
        self.assertEqual(left[-1], made[-1])
        self.assertTrue(other.exists())


class Routing(StateDir):
    """Which device's service a command goes to."""

    def setUp(self):
        super().setUp()
        self.saved = None
        self.p = mock.patch.object(phone, "saved_device", lambda: self.saved)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_quick_target(self):
        self.assertIsNone(phone.quick_target(None))                             # nothing runs: ask USB
        register(IPHONE, 8765, "iphone")
        self.assertEqual(phone.quick_target(None), (IPHONE, "auto"))            # the only one running
        register(IPAD, 8775, "ipad")
        self.assertIsNone(phone.quick_target(None))                             # two, no default: no guess
        self.saved = IPAD
        self.assertEqual(phone.quick_target(None), (IPAD, "auto"))
        self.assertEqual(phone.quick_target("iphone"), (IPHONE, "iphone"))
        self.assertEqual(phone.quick_target(IPAD[-6:]), (IPAD, None))

    def test_two_services_each_get_their_own_commands(self):
        a = FakeService(lambda r: {"ok": True, "result": "iphone", "secs": 0})
        b = FakeService(lambda r: {"ok": True, "result": "ipad", "secs": 0})
        self.addCleanup(a.close); self.addCleanup(b.close)
        register(IPHONE, a.port, "iphone")
        register(IPAD, b.port, "ipad")
        self.assertEqual(phone.call("look", [], device="iphone")["result"], "iphone")
        self.assertEqual(phone.call("look", [], device="ipad")["result"], "ipad")
        self.assertEqual(a.reqs[0]["device"], IPHONE)
        self.assertEqual(b.reqs[0]["route"], "ipad")

    def test_a_refused_route_asks_usb_instead(self):
        a = FakeService(lambda r: {"ok": False, "route_refused": "several devices", "secs": 0} if r.get("route")
                        else {"ok": True, "result": "done", "secs": 0})
        self.addCleanup(a.close)
        register(IPHONE, a.port, "iphone")
        with mock.patch.object(phone, "pick_device", lambda w: (None, "插着 2 台设备")):
            out = phone.call("tap", ["0.5", "0.5"])
        self.assertTrue(out["fatal"])
        self.assertIn("2 台", out["error"])
        self.assertEqual(len(a.reqs), 1)                                         # refused: nothing done
        with mock.patch.object(phone, "pick_device", lambda w: (IPHONE, None)), \
                mock.patch.object(phone, "register", lambda s: (a.port, a.port + 1)):
            self.assertEqual(phone.call("tap", ["0.5", "0.5"])["result"], "done")
        self.assertNotIn("route", a.reqs[-1])

    def test_dead_link_restarts_and_resends_only_unsent(self):
        answers = [{"ok": False, "tunnel_dead": True, "sent": False, "error": "ConnectionError: dial plane is closed"},
                   {"ok": True, "result": "tapped", "secs": 0}]
        a = FakeService(lambda r: answers.pop(0))
        self.addCleanup(a.close)
        register(IPHONE, a.port, "iphone")
        stopped = []
        with mock.patch.object(phone, "_stop_service", lambda s: stopped.append(s)), \
                mock.patch.object(phone, "register", lambda s: (a.port, a.port + 1)):
            out = phone.call("tap", ["0.5", "0.5"], device=IPHONE)
        self.assertEqual(out["result"], "tapped")
        self.assertEqual(stopped, [IPHONE])
        self.assertEqual(len(a.reqs), 2)

    def test_dead_link_after_something_was_sent_is_not_repeated(self):
        a = FakeService(lambda r: {"ok": False, "tunnel_dead": True, "sent": True, "error": "ConnectionError: x"})
        self.addCleanup(a.close)
        register(IPHONE, a.port, "iphone")
        with mock.patch.object(phone, "_stop_service", lambda s: self.fail("must not restart")):
            out = phone.call("drag", ["0.1", "0.1", "0.2", "0.2"], device=IPHONE)
        self.assertFalse(out["ok"])
        self.assertIn("没有重做", out["error"])
        self.assertEqual(len(a.reqs), 1)

    def test_lost_service_resends_only_read_only(self):
        a = FakeService(lambda r: None)                                          # accepts, then closes
        self.addCleanup(a.close)
        register(IPHONE, a.port, "iphone")
        with self.assertRaises(phone.ServiceGone):
            phone.call("tap", ["0.5", "0.5"], device=IPHONE)
        self.assertEqual(len(a.reqs), 1)

    def test_no_service_starts_only_that_device(self):
        b = FakeService(lambda r: {"ok": True, "result": "ipad", "secs": 0})
        self.addCleanup(b.close)
        register(IPAD, b.port, "ipad")
        free = socket.socket(); free.bind(("127.0.0.1", 0)); port = free.getsockname()[1]; free.close()
        register(IPHONE, port, "iphone", pid=None)
        started = []

        def start(serial):
            started.append(serial)
            return False
        with mock.patch.object(phone, "pick_device", lambda w: (IPHONE, None)), \
                mock.patch.object(phone, "register", lambda s: (port, port + 1)), \
                mock.patch.object(phone, "_start_service", start), \
                mock.patch.object(phone, "_cleanup_leftovers", lambda s=None: 0):
            out = phone.call("look", [], device="iphone")
        self.assertTrue(out["fatal"])
        self.assertEqual(started, [IPHONE, IPHONE])                              # two tries, iPhone only
        self.assertEqual(b.reqs, [])


class Stop(StateDir):
    def test_stop_one_leaves_the_other(self):
        a = FakeService(lambda r: {"ok": True, "result": "stopping", "secs": 0})
        b = FakeService(lambda r: {"ok": True, "result": "stopping", "secs": 0})
        self.addCleanup(a.close); self.addCleanup(b.close)
        register(IPHONE, a.port, "iphone")
        register(IPAD, b.port, "ipad")
        killed = []
        with mock.patch.object(phone, "service_pids", lambda serial=None, legacy=False: []), \
                mock.patch.object(phone, "kill_tree", killed.append):
            out = phone.stop_services("ipad")
        self.assertEqual(out["stopped"], "clean")
        self.assertEqual([r["cmd"] for r in b.reqs], ["stop"])
        self.assertEqual(a.reqs, [])
        self.assertIsNone(_server.read_registry()[IPAD]["pid"])
        self.assertEqual(_server.read_registry()[IPHONE]["pid"], 1234)
        self.assertEqual(killed, [])

    def test_leftovers_are_found_per_device(self):
        import psutil

        class P:
            def __init__(self, pid, cmd):
                self.info = {"pid": pid, "cmdline": cmd}
        me = str(ROOT / "phone.py")
        procs = [P(1, ["py", me, "serve", "--device", IPHONE]), P(2, ["py", me, "serve", "--device", IPAD]),
                 P(3, ["py", me, "serve"]), P(4, ["py", "other.py", "serve", IPHONE])]
        with mock.patch.object(psutil, "process_iter", lambda attrs=None: procs):
            self.assertEqual(phone.service_pids(IPHONE), [1])
            self.assertEqual(phone.service_pids(legacy=True), [3])
            self.assertEqual(sorted(phone.service_pids()), [1, 2, 3])

    def test_stop_all_ends_a_service_the_registry_never_knew(self):
        """12-20: an iPhone service of the old version (started before devices.json existed) held 8765 and
        `phone stop --all` said 'nothing was running'."""
        killed = []
        with mock.patch.object(phone, "service_pids", lambda serial=None, legacy=False: [] if serial or legacy else [77]), \
                mock.patch.object(phone, "kill_tree", killed.append):
            out = phone.stop_services(everything=True)
        self.assertEqual(killed, [77])
        self.assertEqual(out["old_services_ended"], 1)

    def test_old_version_dead_link_is_seen_for_read_only_commands(self):
        old = {"ok": False, "error": "ConnectionError: userspace dial plane is closed"}
        self.assertTrue(phone.dead_link(old, "status", []))
        self.assertFalse(phone.dead_link(old, "tap", ["0.5", "0.5"]))          # might have touched: not redone
        self.assertFalse(phone.dead_link({**old, "sent": 0}, "status", []))     # the new version says it itself
        self.assertTrue(phone.dead_link({"ok": False, "tunnel_dead": True, "sent": 0}, "tap", []))
        self.assertFalse(phone.dead_link({"ok": True, "result": "x"}, "status", []))


class ThinClient(StateDir):
    """phonec.py: `live` goes straight to the right running service; anything else is left to phone.py."""

    def setUp(self):
        super().setUp()
        import phonec
        self.phonec = phonec
        self.p = mock.patch.object(phonec, "HERE", self.state)                 # logs/current_device lives here
        self.p.start()
        (Path(self.state) / "logs").mkdir()

    def tearDown(self):
        self.p.stop()
        os.environ.pop("PHONE_SERVICE_DOWN", None)
        super().tearDown()

    def run_fast(self, args):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        out.reconfigure = err.reconfigure = lambda **kw: None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            r = self.phonec.fast(args)
        return r, out.getvalue(), err.getvalue()

    def test_live_answer_is_printed_like_the_full_client(self):
        a = FakeService(lambda r: {"ok": True, "result": {"sent": "swipe", "settled_ms": 764}, "secs": 0.77})
        self.addCleanup(a.close)
        register(IPAD, a.port, "ipad")
        r, out, err = self.run_fast(["scroll", "down", "--settle"])
        self.assertTrue(r)
        self.assertEqual(a.reqs[0], {"cmd": "live", "args": ["scroll", "down", "--settle"], "device": IPAD,
                                     "route": "auto"})
        self.assertEqual(out.strip(), '{\n "sent": "swipe",\n "settled_ms": 764\n}')
        self.assertIn("[0.77s]", err)

    def test_the_default_wins_and_two_without_one_go_to_the_full_client(self):
        a = FakeService(lambda r: {"ok": True, "result": "A", "secs": 0})
        b = FakeService(lambda r: {"ok": True, "result": "B", "secs": 0})
        self.addCleanup(a.close); self.addCleanup(b.close)
        register(IPHONE, a.port, "iphone")
        register(IPAD, b.port, "ipad")
        self.assertIsNone(self.phonec.target())
        (Path(self.state) / "logs" / "current_device").write_text(IPHONE)
        self.assertEqual(self.phonec.target(), (a.port, IPHONE))

    def test_refused_route_sends_nothing_more(self):
        a = FakeService(lambda r: {"ok": False, "route_refused": "several devices", "secs": 0})
        self.addCleanup(a.close)
        register(IPAD, a.port, "ipad")
        r, out, _ = self.run_fast(["tap", "10", "10"])
        self.assertFalse(r)
        self.assertEqual(out, "")

    def test_no_service_sends_nothing(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        register(IPAD, s.getsockname()[1], "ipad")
        s.close()                                        # nothing listens there
        r, out, _ = self.run_fast(["state"])
        self.assertFalse(r)
        self.assertEqual(out, "")
        self.assertEqual(os.environ.get("PHONE_SERVICE_DOWN"), "1")   # phone.py then skips a second try

    def test_errors_go_through_the_full_printer(self):
        a = FakeService(lambda r: {"ok": False, "error": "boom 00008000-FFFFFFFFFFFFFFFF"})
        self.addCleanup(a.close)
        register(IPAD, a.port, "ipad")
        with self.assertRaises(SystemExit) as cm:
            self.run_fast(["state"])
        self.assertEqual(cm.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
