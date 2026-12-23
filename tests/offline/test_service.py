"""The phone service's request rules (phase 5, C), no device: which device a request is for is checked when it
arrives (A/B stand-in devices: a request for the other one reads, locates, touches and cancels nothing), a
`live cancel` drops work that arrived before it wherever that work is waiting (queue, OCR start, model, check),
and two programs never interleave their gestures (cross-process input lock)."""
import asyncio
import json
import multiprocessing as mp
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
if not os.environ.get("PHONE_STATE_DIR"):                # lock files of the tests: never the user's folder
    os.environ["PHONE_STATE_DIR"] = tempfile.mkdtemp(prefix="phone-test-state-")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phone_control.service import commands as phone  # noqa: E402
from phone_control.service import LockedIndigo  # noqa: E402
from phone_control import Device  # noqa: E402
from phone_control import cli as live_cli  # noqa: E402
from phone_control.device import input_lock  # noqa: E402
from test_watch import FakeStream, frame_of, picture  # noqa: E402

UDID_A = "00008000-AAAAAAAAAAAAAAAA"
UDID_B = "00008000-BBBBBBBBBBBBBBBB"


class RecHID:
    """Touch input that records what it was asked to send (and can be slowed down)."""
    name = "indigo"

    def __init__(self, slow: float = 0.0):
        self.sent: list = []
        self.slow = slow

    def down(self, x, y):
        self.sent.append(("down", round(x, 3), round(y, 3), time.monotonic()))
        if self.slow:
            time.sleep(self.slow)

    def move(self, x, y):
        self.sent.append(("move", round(x, 3), round(y, 3), time.monotonic()))

    def up(self, x, y):
        self.sent.append(("up", round(x, 3), round(y, 3), time.monotonic()))

    def button(self, name):
        self.sent.append(("button", name, 0, time.monotonic()))

    def warm_up(self):
        pass

    def close(self):
        pass

    def touches(self):
        return [s for s in self.sent if s[0] == "down"]


class FakePhone:
    """What the service handler uses of phone.Phone."""

    def __init__(self, udid, port, ocr_delay=0.0, hid_slow=0.0):
        self.udid = udid
        self.stream = FakeStream()
        self.stream.port = port
        self.stream.publish(frame_of(picture(1, 60)))
        self.hid = RecHID(hid_slow)
        self._live = Device(self.stream, read_only=False, own_stream=False, hid=self.hid)
        self.live = self._live
        self.frames = True
        self.live_ctx: dict = {}
        self.ocr_delay = ocr_delay
        self.ocr_reads = 0
        self.dispatched: list = []

    async def get_ocr(self):
        await asyncio.sleep(self.ocr_delay)
        me = self

        class O:
            def read(self, img):
                me.ocr_reads += 1
                return []
        return O()

    def _log(self, s):
        pass


class Service(unittest.TestCase):
    def setUp(self):
        self.port = 40000 + os.getpid() % 20000
        self.p = FakePhone(UDID_A, self.port)
        self.holder = {"p": self.p}
        self.lock = asyncio.Lock()
        self.stop = asyncio.Event()
        self._log_dir = phone.LOG_DIR
        self.tmp = tempfile.TemporaryDirectory()
        phone.LOG_DIR = Path(self.tmp.name)                 # live-timing.jsonl of the test, not the user's

    def tearDown(self):
        phone.LOG_DIR = self._log_dir
        self.p._live.close()
        self.tmp.cleanup()

    def req(self, cmd, args, device=None):
        r = {"cmd": cmd, "args": args}
        if device:
            r["device"] = device
        return phone.handle_request(r, self.holder, self.lock, self.stop)

    def run_(self, *coros):
        async def go():
            return await asyncio.gather(*coros)
        return asyncio.run(go())

    def test_other_device_is_refused_before_anything(self):
        """B's tap, shot, locate --tap, cancel and queued commands on A's service: nothing read, located,
        touched or cancelled; A's own work is not disturbed."""
        calls = []
        orig_locate = live_cli._locate
        live_cli._locate = lambda *a, **k: calls.append("locate") or {}
        gen = self.p._live.token()
        try:
            for args in (["tap", "10", "10"], ["shot"], ["cancel"], ["locate", "x", "--tap"], ["state"],
                         ["long-press", "10", "10"], ["scroll", "down"]):
                out, = self.run_(self.req("live", args, device=UDID_B))
                self.assertFalse(out["ok"], args)
                self.assertEqual(out["wrong_device"], UDID_A)
            for cmd in ("tap", "status", "look"):
                out, = self.run_(self.req(cmd, ["x"], device=UDID_B.lower()))
                self.assertFalse(out["ok"])
        finally:
            live_cli._locate = orig_locate
        self.assertEqual((self.p.hid.sent, calls, self.p.ocr_reads), ([], [], 0))
        self.assertEqual(self.p._live.token(), gen)                     # B's cancel did not cancel A
        self.assertEqual(self.p.live_ctx, {})                           # not even OCR was started
        out, = self.run_(self.req("live", ["tap", "10", "10"], device=UDID_A.lower()))
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(self.p.hid.touches()), 1)

    def test_unverifiable_device_is_refused(self):
        self.p.udid = None
        out, = self.run_(self.req("live", ["tap", "10", "10"], device=UDID_A))
        self.assertFalse(out["ok"])
        self.assertEqual(self.p.hid.sent, [])
        self.holder["p"] = None                                         # still starting
        out, = self.run_(self.req("live", ["shot"], device=UDID_A))
        self.assertFalse(out["ok"])

    def test_cancel_drops_a_queued_tap(self):
        async def go():
            await self.lock.acquire()                                    # a long command holds the queue
            t = asyncio.ensure_future(self.req("live", ["tap", "10", "10"]))
            await asyncio.sleep(0.05)
            c = await self.req("live", ["cancel"])
            self.lock.release()
            return await t, c
        out, c = asyncio.run(go())
        self.assertEqual(c["result"], {"cancel": "requested"})
        self.assertTrue(out["result"]["cancelled"])
        self.assertEqual(out["result"]["outcome"], "not_sent")
        self.assertEqual(self.p.hid.sent, [])

    def test_cancel_during_ocr_start(self):
        self.p.ocr_delay = 0.4

        async def go():
            t = asyncio.ensure_future(self.req("live", ["tap", "10", "10"]))
            await asyncio.sleep(0.1)
            await self.req("live", ["cancel"])
            return await t
        out, = self.run_(go())
        self.assertTrue(out["result"].get("cancelled"), out)
        self.assertEqual(self.p.hid.sent, [])

    def test_cancel_during_locate_model_wait(self):
        """locate --tap: the model answers after the cancel; its position is never tapped."""
        from phone_control import vision
        orig = vision.locate
        started = threading.Event()

        def slow_locate(frame, target, **k):
            started.set()
            time.sleep(0.4)
            return vision.Located(found=True, x=15, y=15, frame=frame.seq, ms=400, source=frame)
        vision.locate = slow_locate
        try:
            async def go():
                t = asyncio.ensure_future(self.req("live", ["locate", "按钮", "--tap"]))
                await asyncio.to_thread(started.wait, 5)
                await self.req("live", ["cancel"])
                return await t
            out, = self.run_(go())
        finally:
            vision.locate = orig
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.p.hid.sent, [], out)
        self.assertIn("cancel", json.dumps(out["result"]))

    def test_cancel_during_a_long_press_lifts_and_says_so(self):
        async def go():
            t = asyncio.ensure_future(self.req("live", ["long-press", "10", "10", "1.0"]))
            await asyncio.sleep(0.3)
            await self.req("live", ["cancel"])
            return await t
        out, = self.run_(go())
        r = out["result"]
        self.assertEqual([s[0] for s in self.p.hid.sent], ["down", "up"])  # pressed, then lifted early
        self.assertLess(self.p.hid.sent[1][3] - self.p.hid.sent[0][3], 0.8)
        self.assertIn(r.get("outcome"), ("sent_interrupted",), r)

    def test_tap_then_next_command_is_sent_once(self):
        out1, = self.run_(self.req("live", ["tap", "10", "10", "--settle", "0.3"]))
        out2, = self.run_(self.req("live", ["tap", "20", "20"]))
        self.assertTrue(out1["ok"] and out2["ok"], (out1, out2))
        self.assertEqual(len(self.p.hid.touches()), 2)

    def test_cancel_has_no_effect_on_later_work(self):
        self.run_(self.req("live", ["cancel"]))
        out, = self.run_(self.req("live", ["tap", "10", "10"]))
        self.assertEqual(len(self.p.hid.touches()), 1, out)


class FakePlugged:
    """phone.Plugged with fixed answers: which serials usbmux sees and their classes."""

    def __init__(self, serials, classes=None):
        self.serials, self.classes, self.asked = list(serials), dict(classes or {}), 0

    async def now(self):
        self.asked += 1
        return list(self.serials)

    async def kind(self, serial):
        return self.classes.get(serial, "")


class TwoDevicesRoute(Service):
    """Two devices plugged in: a command whose device came from the registry alone (`route`) runs only when that
    choice is not a guess; a dead link to the device is reported with whether anything was sent, and the service
    stops; a service whose device is unplugged stops by itself."""

    def setUp(self):
        super().setUp()
        self.saved = None
        self.ps = mock.patch.object(phone, "saved_device", lambda: self.saved)
        self.ps.start()

    def tearDown(self):
        self.ps.stop()
        super().tearDown()

    def routed(self, route, plugged, cmd="live", args=("state",)):
        self.holder["plugged"] = plugged
        r = {"cmd": cmd, "args": list(args), "device": UDID_A, "route": route}
        out, = self.run_(phone.handle_request(r, self.holder, self.lock, self.stop))
        return out

    def test_auto_route_only_when_alone_or_default(self):
        self.assertTrue(self.routed("auto", FakePlugged([UDID_A]))["ok"])
        out = self.routed("auto", FakePlugged([UDID_A, UDID_B]))
        self.assertFalse(out["ok"])
        self.assertIn("route_refused", out)
        self.saved = UDID_A
        self.assertTrue(self.routed("auto", FakePlugged([UDID_A, UDID_B]))["ok"])
        self.assertIn("route_refused", self.routed("auto", FakePlugged([UDID_B])))    # not plugged in any more

    def test_class_route_only_when_the_only_one(self):
        both = {UDID_A: "iphone", UDID_B: "ipad"}
        self.assertTrue(self.routed("iphone", FakePlugged([UDID_A, UDID_B], both))["ok"])
        self.assertIn("route_refused", self.routed("ipad", FakePlugged([UDID_A, UDID_B], both)))
        two = {UDID_A: "iphone", UDID_B: "iphone"}
        self.assertIn("route_refused", self.routed("iphone", FakePlugged([UDID_A, UDID_B], two)))

    def test_refused_route_touches_nothing(self):
        out = self.routed("auto", FakePlugged([UDID_A, UDID_B]), args=("tap", "10", "10"))
        self.assertIn("route_refused", out)
        self.assertEqual(self.p.hid.touches(), [])

    def test_ping_answers_without_the_queue(self):
        out, = self.run_(phone.handle_request({"cmd": "ping", "args": []}, self.holder, self.lock, self.stop))
        self.assertEqual(out["result"]["device"], UDID_A)

    def dead(self, sent_inputs: int):
        async def boom(p, cmd, args):
            p.sent += sent_inputs
            raise ConnectionError("userspace dial plane is closed")
        self.p.sent = 0
        with mock.patch.object(phone, "dispatch", boom):
            async def go():
                out = await phone.handle_request({"cmd": "tap", "args": ["x"], "device": UDID_A}, self.holder,
                                                 self.lock, self.stop)
                await asyncio.sleep(0.4)
                return out, self.stop.is_set()
            with mock.patch.object(phone.threading, "Timer", mock.MagicMock()):
                return asyncio.run(go())

    def test_dead_link_nothing_sent(self):
        out, stopped = self.dead(0)
        self.assertTrue(out["tunnel_dead"])
        self.assertFalse(out["sent"])
        self.assertTrue(stopped)

    def test_dead_link_after_an_input(self):
        out, stopped = self.dead(1)
        self.assertTrue(out["tunnel_dead"])
        self.assertTrue(out["sent"])
        self.assertTrue(stopped)

    def test_other_errors_do_not_stop_the_service(self):
        async def boom(p, cmd, args):
            raise ValueError("unknown command")
        with mock.patch.object(phone, "dispatch", boom):
            out, = self.run_(phone.handle_request({"cmd": "tap", "args": []}, self.holder, self.lock, self.stop))
        self.assertNotIn("tunnel_dead", out)
        self.assertFalse(self.stop.is_set())

    def test_tunnel_words(self):
        self.assertTrue(phone.tunnel_dead(ConnectionError("userspace dial plane is closed")))
        self.assertTrue(phone.tunnel_dead(RuntimeError("ConnectionError: userspace dial plane is closed")))
        self.assertTrue(phone.tunnel_dead(EOFError()))
        self.assertFalse(phone.tunnel_dead(ValueError("x")))
        self.assertFalse(phone.tunnel_dead(TimeoutError()))

    def test_unplugged_device_stops_its_service(self):
        plugged = FakePlugged([UDID_A, UDID_B])

        async def go():
            task = asyncio.ensure_future(phone.watch_plugged(self.p, self.stop, plugged, every=0.01))
            await asyncio.sleep(0.1)
            first = self.stop.is_set()
            plugged.serials = [UDID_B]                   # A unplugged, B still there
            await asyncio.wait_for(self.stop.wait(), 2)
            task.cancel()
            return first
        with mock.patch.object(phone.threading, "Timer", mock.MagicMock()):
            self.assertFalse(asyncio.run(go()))
        self.assertTrue(self.stop.is_set())

    def test_usbmux_error_is_not_unplugged(self):
        """Not being able to ask usbmux (Apple's USB service dropping everything for a moment) stops nothing."""
        plugged = FakePlugged([UDID_A])

        async def blind():
            plugged.asked += 1
            return None
        plugged.now = blind

        async def go():
            task = asyncio.ensure_future(phone.watch_plugged(self.p, self.stop, plugged, every=0.01))
            await asyncio.sleep(0.2)
            task.cancel()
            return plugged.asked
        with mock.patch.object(phone.threading, "Timer", mock.MagicMock()):
            self.assertGreater(asyncio.run(go()), 3)
        self.assertFalse(self.stop.is_set())
        self.assertIn("usbmux", asyncio.run(phone.route_refused(UDID_A, "auto", plugged)))


class StreamRetry(unittest.TestCase):
    """The live stream: when it does not start the service uses screenshots and says why; it tries again every
    30 s and switches back as soon as the stream works."""

    def test_back_to_live_after_a_retry(self):
        from phone_control.service import connect
        tries = []

        class FS:
            def __init__(self, serial=None, port=None, wifi=False):
                self.error = "StreamError: start_failed: the stream process exited"
                tries.append(port)

            def wait_ready(self, timeout=35):
                return len(tries) >= 3

            def stop(self):
                return "stopped"
        p = connect.PhoneBase.__new__(connect.PhoneBase)
        p.serial, p.stream_port, p.frames, p.wifi = UDID_A, 8776, None, False
        p.eyes_reason = connect.stream_reason("StreamError: start_failed: x")
        self.assertIn("screenshots", p.eyes)
        self.assertIn("画面进程", p.eyes)

        async def go():
            task = asyncio.ensure_future(p._retry_stream(every=0.01))
            for _ in range(200):
                await asyncio.sleep(0.01)
                if p.frames is not None:
                    break
            task.cancel()
        with mock.patch.object(connect, "FrameSource", FS):
            asyncio.run(go())
        self.assertIsNotNone(p.frames)
        self.assertEqual(p.eyes, "live stream")
        self.assertEqual(tries, [8776, 8776, 8776])

    def test_reasons(self):
        from phone_control.service.connect import stream_reason
        self.assertIn("占用", stream_reason("StreamError: busy: port 8766 is used by another program"))
        self.assertIn("锁", stream_reason("StreamError: locked: x"))
        self.assertEqual(stream_reason(None), "unknown")


class SilentMoment(unittest.TestCase):
    """Regression (real device, 2026-12-18): right after a reader joins, serve-web flags the device silent for a
    moment; a gesture then was refused at once. It now waits up to 3 s; a lasting silence is still refused."""

    def test_short_silence_then_sent_once(self):
        p = FakePhone(UDID_A, 47000 + os.getpid() % 1000)
        p.stream.st = "stalled"
        threading.Timer(0.4, lambda: setattr(p.stream, "st", "live")).start()
        t0 = time.monotonic()
        p._live.tap(10, 10)
        self.assertGreater(time.monotonic() - t0, 0.35)
        self.assertEqual(len(p.hid.touches()), 1)
        p._live.close()

    def test_lasting_silence_is_refused_unsent(self):
        from phone_control import ControlError
        p = FakePhone(UDID_A, 48000 + os.getpid() % 1000)
        p.stream.st = "stalled"
        with self.assertRaises(ControlError) as cm:
            p._live.tap(10, 10)
        self.assertIs(cm.exception.sent, False)
        self.assertEqual(p.hid.sent, [])
        p._live.close()


def _hold_input(port, hold, ready, path):
    """Another program: takes the device's input lock for HOLD seconds (as a gesture would)."""
    from phone_control.device import input_lock as il
    lk = il(port)
    lk.acquire(10)
    lk.set_state(f"busy test pid={os.getpid()}")
    Path(path).write_text(str(time.monotonic()))
    ready.set()
    time.sleep(hold)
    lk.set_state("idle")
    lk.release()


def _die_holding(port, ready):
    from phone_control.device import input_lock as il
    lk = il(port)
    lk.acquire(10)
    lk.set_state(f"busy swipe pid={os.getpid()}")
    ready.set()
    time.sleep(0.2)
    os._exit(9)                                                     # dies with a finger down


class InputOwnership(unittest.TestCase):
    def setUp(self):
        self.port = 30000 + os.getpid() % 10000

    def test_a_second_program_waits_for_the_gesture_of_the_first(self):
        p = FakePhone(UDID_A, self.port)
        ctx = mp.get_context("spawn")
        ready = ctx.Event()
        with tempfile.TemporaryDirectory() as tmp:
            pr = ctx.Process(target=_hold_input, args=(self.port, 0.6, ready, str(Path(tmp) / "t")))
            pr.start()
            self.assertTrue(ready.wait(30))
            t0 = time.monotonic()
            a = p._live.tap(10, 10)
            waited = time.monotonic() - t0
            pr.join(10)
        p._live.close()
        self.assertGreater(waited, 0.3)                              # waited for the other program
        self.assertEqual(len(p.hid.touches()), 1)
        self.assertEqual(p._live.input_recoveries, 0)
        self.assertEqual(a.kind, "tap")

    def test_holder_dies_mid_gesture_lift_first_no_replay(self):
        p = FakePhone(UDID_A, self.port + 1)
        ctx = mp.get_context("spawn")
        ready = ctx.Event()
        pr = ctx.Process(target=_die_holding, args=(self.port + 1, ready))
        pr.start()
        self.assertTrue(ready.wait(30))
        pr.join(10)
        lifted = []
        orig = p._live._recover_input

        def rec(prev):
            lifted.append(prev)
        p._live._recover_input = rec
        p._live.tap(10, 10)
        p._live.close()
        self.assertEqual(len(lifted), 1)
        self.assertIn("busy swipe", lifted[0])
        self.assertEqual(len(p.hid.touches()), 1)                    # only our tap, nothing replayed
        lk = input_lock(self.port + 1)
        lk.acquire(2)
        self.assertEqual(lk.previous_state, "idle")
        lk.release()

    def test_service_input_wrapper_holds_the_lock_from_start_to_end(self):
        """The service's own (non-live) gestures go through LockedIndigo: an independent program waits."""
        events = []

        class RawIndigo:
            async def send_digitizer(self, x, y, ev):
                events.append(("dig", ev, time.monotonic()))

            async def tap(self, x, y, hold=0.05):
                events.append(("tap", 0, time.monotonic()))

        from pymobiledevice3.remote.core_device.hid_service import (
            DIGITIZER_EVENT_START, DIGITIZER_EVENT_POSITION, DIGITIZER_EVENT_END)
        li = LockedIndigo(RawIndigo(), self.port + 2)
        other = input_lock(self.port + 2)

        async def go():
            await li.send_digitizer(0.1, 0.1, DIGITIZER_EVENT_START)
            held = await asyncio.to_thread(lambda: _try(other))
            await li.send_digitizer(0.2, 0.2, DIGITIZER_EVENT_POSITION)
            await li.send_digitizer(0.2, 0.2, DIGITIZER_EVENT_END)
            free = await asyncio.to_thread(lambda: _try(other))
            await li.tap(0.3, 0.3)
            return held, free
        held, free = asyncio.run(go())
        self.assertEqual((held, free), (False, True))
        self.assertEqual([e[0] for e in events], ["dig", "dig", "dig", "tap"])

        class Failing(RawIndigo):
            async def send_digitizer(self, x, y, ev):
                if ev == DIGITIZER_EVENT_POSITION:
                    raise OSError("tunnel gone")
                events.append(("dig", ev, time.monotonic()))
        lf = LockedIndigo(Failing(), self.port + 3)

        async def broken():
            await lf.send_digitizer(0.1, 0.1, DIGITIZER_EVENT_START)
            with self.assertRaises(OSError):
                await lf.send_digitizer(0.2, 0.2, DIGITIZER_EVENT_POSITION)
        asyncio.run(broken())
        nxt = input_lock(self.port + 3)
        nxt.acquire(1)                                   # freed after the failure ...
        self.assertTrue(nxt.previous_state.startswith("busy"))   # ... marked busy: the next holder lifts first
        nxt.release()


def _try(lock):
    try:
        lock.acquire(0.05)
    except Exception:  # noqa: BLE001
        return False
    lock.release()
    return True


class KeepClipboard(unittest.TestCase):
    """`phone type` pastes through the device clipboard; what was on it before goes back (12-20: a prepared list
    for a shortcut was replaced by a typed word)."""

    def make(self, clip, fail_get=False):
        from phone_control.service.keys import KeysMixin

        class P(KeysMixin):
            frames = None

            def __init__(self):
                self.clip, self.events = clip, []

            async def wait_still(self, *a):
                return None

            async def get_clipboard(self):
                if fail_get:
                    raise ConnectionError("no")
                return self.clip

            async def set_clipboard(self, text):
                self.clip = text
                self.events.append(("set", text))

            async def key(self, combo):
                self.events.append(("key", combo, self.clip))

            def _log(self, what):
                pass
        return P()

    def test_text_goes_back_after_the_paste(self):
        p = self.make("IMG_1|2023年6月22日\nIMG_2|2023年6月23日")
        out = asyncio.run(p.type_text("测速A2"))
        self.assertEqual(out["clipboard"], "kept")
        self.assertIn(("key", "cmd+v", "测速A2"), p.events)          # the paste saw the typed text
        self.assertEqual(p.clip, "IMG_1|2023年6月22日\nIMG_2|2023年6月23日")

    def test_no_text_before_is_said(self):
        p = self.make(None)
        out = asyncio.run(p.type_text("x"))
        self.assertIn("no text", out["clipboard"])
        self.assertEqual(p.clip, "x")
        p = self.make(None, fail_get=True)
        self.assertEqual(asyncio.run(p.type_text("y"))["typed"], "y")


class WifiControl(unittest.TestCase):
    """Plan 5.1: over Wi-Fi no finger stays down (lift before each press, 1.5 s limit), a dead link stops the
    service, and `--wifi` only reaches a device this PC knows that is not plugged in."""

    class Raw:
        def __init__(self):
            self.sent = []

        async def send_digitizer(self, x, y, ev):
            self.sent.append(("dig", ev))

        async def tap(self, nx, ny, hold=0.05):
            self.sent.append(("tap", hold))

    def test_lift_first_and_press_limit(self):
        from phone_control.service.connect import LockedIndigo
        from pymobiledevice3.remote.core_device.hid_service import (DIGITIZER_EVENT_END, DIGITIZER_EVENT_POSITION,
                                                                    DIGITIZER_EVENT_START)
        raw = self.Raw()
        li = LockedIndigo(raw, 49001, wifi=True)
        li.WIFI_MAX_PRESS = 0.1

        async def go():
            await li.tap(0.5, 0.5, hold=5)
            await li.send_digitizer(0.1, 0.1, DIGITIZER_EVENT_START)
            await asyncio.sleep(0.3)                      # held too long: lifted by the limit
            await li.send_digitizer(0.2, 0.2, DIGITIZER_EVENT_POSITION)
            await li.send_digitizer(0.2, 0.2, DIGITIZER_EVENT_END)
        asyncio.run(go())
        self.assertEqual(raw.sent[0], ("dig", DIGITIZER_EVENT_END))         # lift before the tap
        self.assertEqual(raw.sent[1], ("tap", 0.1))                          # hold capped
        self.assertEqual(raw.sent[2:], [("dig", DIGITIZER_EVENT_END), ("dig", DIGITIZER_EVENT_START),
                                        ("dig", DIGITIZER_EVENT_END)])      # lift, press, lifted by the limit
        usb = self.Raw()
        asyncio.run(LockedIndigo(usb, 49002).tap(0.5, 0.5, hold=2))
        self.assertEqual(usb.sent, [("tap", 2)])                             # USB unchanged

    def test_dead_link_stops_the_service(self):
        stop = asyncio.Event()
        state = {"alive": True}
        p = mock.MagicMock()
        p.link_alive = lambda: state["alive"]

        async def go():
            task = asyncio.ensure_future(phone.watch_link(p, stop, every=0.01, grace=0.1))
            await asyncio.sleep(0.1)
            first = stop.is_set()
            state["alive"] = False
            await asyncio.wait_for(stop.wait(), 2)
            task.cancel()
            return first
        with mock.patch.object(phone.threading, "Timer", mock.MagicMock()):
            self.assertFalse(asyncio.run(go()))

    def test_wifi_services_go_over_the_open_tunnel(self):
        """12-22: a second Wi-Fi lockdown (for the app list) ended the heartbeat of the first, and the link with it."""
        import asyncio
        from phone_control.service.connect import PhoneBase
        p = PhoneBase.__new__(PhoneBase)
        p.wifi, p.serial, p.udid, p.rsd = True, UDID_A, UDID_A, object()
        with mock.patch("pymobiledevice3.lockdown.get_mobdev2_lockdowns", side_effect=AssertionError("second link")):
            self.assertIs(asyncio.run(p.lockdown()), p.rsd)
            p.rsd = None
            with self.assertRaises(ConnectionError):
                asyncio.run(p.lockdown())

    def test_wifi_target_is_a_known_unplugged_device(self):
        from phone_control.service import client
        reg = {UDID_A: {"kind": "ipad"}, UDID_B: {"kind": "iphone"}}
        with mock.patch.object(client, "read_registry", return_value=reg):
            self.assertEqual(client.wifi_target("ipad", []), UDID_A)
            self.assertEqual(client.wifi_target(UDID_B[-6:], []), UDID_B)
            self.assertIsNone(client.wifi_target("ipad", [UDID_A]))          # plugged in: stays on USB
            self.assertIsNone(client.wifi_target("0000-unknown", []))


if __name__ == "__main__":
    unittest.main()
