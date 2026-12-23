"""Device.watch_region / RegionSample: the fixed delivery rules (phase 5, B). No device: a stand-in stream the test
feeds frame by frame (each carries its own number in the watched area), plus the fake serve-web of test_live for
the stream-level session reset and for a second control program."""
import sys
import threading
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
import os as _os, tempfile as _tempfile  # noqa: E402
if not _os.environ.get("PHONE_STATE_DIR"):               # lock files of the tests: never the project's
    _os.environ["PHONE_STATE_DIR"] = _tempfile.mkdtemp(prefix="phone-test-state-")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import av  # noqa: E402

from phone_control import Device, FrameTimeout, RegionError, RegionSample, StaleFrame  # noqa: E402
from phone_control.frame import Frame  # noqa: E402

W, H = 640, 480                 # visible = native (rotation 0) unless a test turns it
BOX = (100, 100, 400, 300)


class FakeStream:
    """The Stream interface Device / RegionWatch use, fed by the test (publish)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._latest = None
        self.seq = 0
        self.epoch = 1
        self.closed = False
        self.port = 0
        self.on_reset = []
        self.st = "live"
        self.server = type("S", (), {"owned": False, "serial": None, "release": lambda s: "test"})()

    def latest(self):
        return self._latest

    def publish(self, f: Frame) -> Frame:
        with self._cond:
            self.seq += 1
            f.seq, f.epoch, f.t_recv = self.seq, self.epoch, time.monotonic()
            self._latest = f
            self._cond.notify_all()
        return f

    def new_epoch(self):
        with self._cond:
            self.epoch += 1

    def wait_frame(self, after=0, timeout=5.0):
        with self._cond:
            ok = self._cond.wait_for(lambda: (self._latest is not None and self._latest.seq > after) or self.closed,
                                     timeout=timeout)
            if ok and not self.closed:
                return self._latest
        raise FrameTimeout(self.state())

    def state(self):
        return {"state": "closed" if self.closed else self.st, "online": self.st != "stalled", "fresh": True,
                "since_frame_s": 0.0, "still_for_s": 0.0, "seq": self.seq, "error": None}

    def stats(self):
        return {}

    def close(self):
        with self._cond:
            self.closed = True
            self._cond.notify_all()
        return "closed"


def picture(number: int, fill: int, outside: int = 230, w: int = W, h: int = H):
    """Grey picture: FILL inside BOX (below the number), the frame NUMBER as 16 bit blocks at the top of BOX,
    OUTSIDE elsewhere (a change outside the box only changes OUTSIDE)."""
    g = np.full((h, w), outside, np.uint8)
    l, t, r, b = BOX
    g[t:b, l:r] = fill
    for i in range(16):
        g[t + 4:t + 20, l + 4 + i * 18:l + 20 + i * 18] = 250 if (number >> i) & 1 else 5
    return g


def frame_of(gray, rotation: int = 0) -> Frame:
    """A stream frame whose native picture is GRAY turned back by ROTATION (so it is seen upright as GRAY)."""
    k = {0: 0, 90: 1, 180: 2, 270: 3}[rotation]
    native = np.ascontiguousarray(np.rot90(gray, k))
    hh, ww = native.shape
    yuv = np.empty((hh * 3 // 2, ww), np.uint8)
    yuv[:hh] = native
    yuv[hh:] = 128
    fr = av.VideoFrame.from_ndarray(yuv, format="yuv420p")
    now = time.monotonic()
    return Frame(seq=0, t_recv=now, t_decoded=now, wall=time.time(), key=True, rotation=rotation,
                 display=(ww, hh), _av=fr)


def number_in(img) -> int:
    """Read the 16 bit number back from a delivered crop (RGB, BOX-relative)."""
    a = np.asarray(img.convert("L"))
    n = 0
    for i in range(16):
        if a[12, 12 + i * 18] > 128:
            n |= 1 << i
    return n


class FixedDelivery(unittest.TestCase):
    def setUp(self):
        self.st = FakeStream()
        self.dev = Device(self.st, read_only=True, own_stream=False)

    def tearDown(self):
        self.dev.close()

    def run_handler(self, w, got: list, entered: threading.Event, release: threading.Event, errors: list):
        def go():
            try:
                for s in w:
                    got.append(s)
                    if len(got) == 1:
                        entered.set()
                        release.wait(10)
            except BaseException as e:  # noqa: BLE001
                errors.append(e)
        t = threading.Thread(target=go)
        t.start()
        return t

    def test_slow_handler_gets_3_then_100(self):
        """1 baseline, 2 outside only, 3 in the box (handler holds it), 4..100 alternate in the box, each read
        by the observer before the next: 2 delivered (3, 100), 96 replaced, 0 skipped; pixels match metadata;
        another control program answers meanwhile."""
        from test_live import FakeServeWeb, aus
        a = aus()
        fake = FakeServeWeb([(0, a[0], 0.0), (4, b'{"rotation": 90}', 0.05), (2, a[1], 0.1)])
        ctl = Device.connect(read_only=False, port=fake.port, _server=fake, timeout=10, hid="web")
        try:
            w = self.dev.watch_region(BOX)
            got, errors = [], []
            entered, release = threading.Event(), threading.Event()
            self.st.publish(frame_of(picture(1, 60)))
            self.assertTrue(w._wait_observed(1))
            self.st.publish(frame_of(picture(1, 60, outside=40)))         # outside the box only
            self.assertTrue(w._wait_observed(2))
            t = self.run_handler(w, got, entered, release, errors)
            self.st.publish(frame_of(picture(3, 200)))
            self.assertTrue(entered.wait(5))                                # the handler holds frame 3
            for i in range(4, 101):
                self.st.publish(frame_of(picture(i, 200 if i % 2 else 60)))
                self.assertTrue(w._wait_observed(i))
            self.assertTrue(w._wait_pending(100))
            t_ctl = time.monotonic()
            ctl.tap(5, 5)                                                   # the other control program
            self.assertLess(time.monotonic() - t_ctl, 1.0)
            self.assertEqual(len([p for p in fake.posts if p[0] == "/touch" and p[1].get("x") != 0]), 2)
            release.set()
            deadline = time.monotonic() + 5
            while len(got) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            w.close()
            t.join(5)
            self.assertEqual(errors, [])
            st = w.stats()
            self.assertEqual((st["delivered"], st["replaced"], st["skipped_upstream"]), (2, 96, 0))
            self.assertEqual([s.seq for s in got], [3, 100])
            for s in got:
                self.assertIsInstance(s, RegionSample)
                self.assertEqual(number_in(s.image), s.seq)                 # pixels and metadata: same frame
                self.assertEqual((s.box, s.size, s.rotation, s.epoch), (BOX, (W, H), 0, 1))
                self.assertEqual(s.image.size, (300, 200))
            with self.assertRaises(Exception):
                got[0].seq = 5                                              # frozen
            self.assertFalse(st["pending"])
        finally:
            ctl.close()
            fake.close()

    def test_close_while_handling_3(self):
        w = self.dev.watch_region(BOX)
        got, errors = [], []
        entered, release = threading.Event(), threading.Event()
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        t = self.run_handler(w, got, entered, release, errors)
        self.st.publish(frame_of(picture(3, 200)))
        self.assertTrue(entered.wait(5))
        for i in range(4, 10):
            self.st.publish(frame_of(picture(i, 200 if i % 2 else 60)))
            w._wait_observed(self.st.seq)
        w.close()
        w.close()                                                           # idempotent
        self.st.publish(frame_of(picture(99, 60)))
        release.set()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual([s.seq for s in got], [2])                          # nothing after close
        self.assertFalse(w._thread.is_alive())
        self.assertEqual(errors, [])

    def test_close_wakes_a_waiting_iterator(self):
        w = self.dev.watch_region(BOX)
        done = threading.Event()
        threading.Thread(target=lambda: (list(w), done.set())).start()
        time.sleep(0.1)
        w.close()
        self.assertTrue(done.wait(2))

    def test_reconnect_while_handling_drops_the_old_pending(self):
        w = self.dev.watch_region(BOX)
        got, errors = [], []
        entered, release = threading.Event(), threading.Event()
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        t = self.run_handler(w, got, entered, release, errors)
        self.st.publish(frame_of(picture(2, 200)))
        self.assertTrue(entered.wait(5))
        self.st.publish(frame_of(picture(3, 60)))                            # pending, old epoch
        w._wait_pending(3)
        self.st.new_epoch()                                                  # reconnect / session reset
        self.st.publish(frame_of(picture(4, 60)))                            # new baseline: no event
        w._wait_observed(4)
        self.assertFalse(w.stats()["pending"])
        self.st.publish(frame_of(picture(5, 200)))                           # a real change on the new epoch
        w._wait_pending(5)
        release.set()
        deadline = time.monotonic() + 5
        while len(got) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        w.close()
        t.join(5)
        self.assertEqual([(s.seq, s.epoch) for s in got], [(2, 1), (5, 2)])
        self.assertGreaterEqual(w.stats()["dropped_stale"], 1)

    def test_pending_of_an_old_epoch_is_never_delivered(self):
        """Taken by the caller after the stream moved on to a new epoch (the observer had no frame of it yet)."""
        w = self.dev.watch_region(BOX)
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        self.st.publish(frame_of(picture(2, 200)))
        w._wait_pending(2)
        self.st.new_epoch()                                                  # no frame of the new epoch yet
        res = []
        threading.Thread(target=lambda: res.append(next(w, None)), daemon=True).start()
        time.sleep(0.3)
        w.close()
        time.sleep(0.1)
        self.assertEqual(res, [None])
        self.assertEqual(w.stats()["delivered"], 0)

    def test_handler_exception_and_with_block(self):
        with self.assertRaises(ZeroDivisionError):
            with self.dev.watch_region(BOX) as w:
                self.st.publish(frame_of(picture(1, 60)))
                w._wait_observed(1)
                self.st.publish(frame_of(picture(2, 200)))
                for s in w:
                    1 / 0
        self.assertTrue(w.closed)
        self.assertFalse(w._thread.is_alive())
        self.assertIsNotNone(self.dev.latest())                              # the device stays open

    def test_device_close_closes_its_subscriptions(self):
        w = self.dev.watch_region(BOX)
        self.dev.close()
        self.assertTrue(w.closed)
        self.assertEqual(list(w), [])

    def test_small_changes_add_up_and_first_frame_is_only_a_baseline(self):
        box = (96, 96, 416, 296)                                             # 40 x 25 cells of 8 px: 1000 cells
        w = self.dev.watch_region(box, timeout=0.5)
        self.st.publish(frame_of(picture(7, 100)))
        w._wait_observed(1)
        self.assertFalse(w.stats()["pending"])                               # baseline only
        g = picture(7, 100)
        l, t = box[0], box[1]
        g[t + 152:t + 160, l + 8:l + 16] = 255                               # one cell: 0.1% < min_share 0.2%
        self.st.publish(frame_of(g))
        w._wait_observed(2)
        self.assertFalse(w.stats()["pending"])
        g2 = g.copy()
        g2[t + 152:t + 160, l + 24:l + 40] = 255                             # +2 cells vs the baseline: 0.3%
        self.st.publish(frame_of(g2))
        w._wait_observed(3)
        s = next(w)
        self.assertEqual(s.seq, 3)
        with self.assertRaises(FrameTimeout):
            next(w)                                                         # nothing more in 0.5 s
        w.close()

    def test_each_timeout_waits_its_full_time(self):
        """Regression (real device, 2026-12-18): after one FrameTimeout the next call raised again at once, so a
        caller that kept iterating spun. Every call waits TIMEOUT again; a change after timeouts is delivered."""
        w = self.dev.watch_region(BOX, timeout=0.3)
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        for _ in range(3):
            t0 = time.monotonic()
            with self.assertRaises(FrameTimeout):
                next(w)
            self.assertGreaterEqual(time.monotonic() - t0, 0.28)
        self.st.publish(frame_of(picture(2, 200)))
        self.assertEqual(next(w).seq, 2)
        w.close()

    def test_box_rules(self):
        self.st.publish(frame_of(picture(1, 60)))
        for bad in ((-1, 0, 10, 10), (0, 0, W + 1, 10), (10, 10, 10, 20), (0, 0, 5)):
            with self.assertRaises(RegionError):
                self.dev.watch_region(bad)
        w = self.dev.watch_region((W - 50, H - 40, W, H))                    # right / bottom edges excluded
        self.st.publish(frame_of(picture(2, 60, outside=10)))
        w._wait_observed(2)
        s = next(w)
        self.assertEqual(s.image.size, (50, 40))
        w.close()

    def test_rotations_crop_the_right_pixels(self):
        for rot in (0, 90, 180, 270):
            st = FakeStream()
            dev = Device(st, read_only=True, own_stream=False)
            try:
                g1, g2 = picture(11, 60), picture(12, 200)
                f1 = st.publish(frame_of(g1, rot))
                self.assertEqual(f1.size, (W, H))
                w = dev.watch_region(BOX)
                w._wait_observed(1)
                f2 = st.publish(frame_of(g2, rot))
                w._wait_observed(2)
                s = next(w)
                exp = g2[BOX[1]:BOX[3], BOX[0]:BOX[2]].astype(np.float32)
                exp = np.clip((exp - 16) * 255 / 219, 0, 255)                # limited-range test frames
                got = np.asarray(s.image.convert("L"), np.int16)
                self.assertLess(float(np.abs(got - exp).mean()), 3.0, rot)
                self.assertEqual((s.seq, s.rotation, number_in(s.image)), (2, rot, 12))
                w.close()
            finally:
                dev.close()

    def test_turn_that_leaves_the_box_outside_raises(self):
        w = self.dev.watch_region((450, 100, 600, 200))                      # inside 640x480, outside 480x640
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        portrait = np.full((W, H), 120, np.uint8)                            # 480 wide, 640 high
        self.st.publish(frame_of(portrait))
        with self.assertRaises(RegionError):
            next(w)
        self.assertTrue(w.closed)

    def test_turn_rebuilds_the_baseline_without_an_event(self):
        w = self.dev.watch_region(BOX, timeout=0.4)
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        self.st.publish(frame_of(picture(1, 60), rotation=180))              # turned: same upright picture
        w._wait_observed(2)
        self.assertEqual(w.stats()["rebaselines"], 2)
        with self.assertRaises(FrameTimeout):
            next(w)
        w.close()

    def test_degraded_frame_crops_at_full_size(self):
        w = self.dev.watch_region(BOX)
        self.st.publish(frame_of(picture(1, 60)))
        w._wait_observed(1)
        small = picture(2, 200)[::2, ::2]
        g = np.full((H, W), 128, np.uint8)
        g[:H // 2, :W // 2] = small                                          # shrunk into the corner, grey around
        f = frame_of(g)
        f2 = self.st.publish(f)
        self.assertTrue(f2.degraded)
        w._wait_observed(2)
        s = next(w)
        self.assertEqual(s.image.size, (300, 200))
        self.assertEqual(number_in(s.image), 2)
        w.close()

    def test_stale_and_not_fresh_frames_do_not_count(self):
        w = self.dev.watch_region(BOX, timeout=0.4)
        f = frame_of(picture(1, 60))
        f.fresh = False                                                      # serve-web's cached keyframe
        self.st.publish(f)
        w._wait_observed(1)
        self.st.publish(frame_of(picture(2, 200)))                           # first valid frame: baseline only
        w._wait_observed(2)
        with self.assertRaises(FrameTimeout):
            next(w)
        w.close()


class WaitStill(unittest.TestCase):
    def setUp(self):
        self.st = FakeStream()
        self.dev = Device(self.st, read_only=True, own_stream=False)
        self.st.publish(frame_of(picture(1, 60)))

    def tearDown(self):
        self.st.close()

    def feed(self, frames, every=0.03):
        def go():
            for f in frames:                                                 # made lazily: received when published
                time.sleep(every)
                self.st.publish(f)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t

    def test_still_returns(self):
        time.sleep(0.35)
        self.assertEqual(self.dev.wait_still(BOX, quiet=0.3, timeout=2).seq, 1)

    def test_moving_times_out_as_live(self):
        self.feed(frame_of(picture(i, 60 if i % 2 else 200)) for i in range(60))
        with self.assertRaises(FrameTimeout) as cm:
            self.dev.wait_still(BOX, quiet=0.3, timeout=1.0)
        self.assertEqual(cm.exception.state["state"], "live")

    def test_stalled_is_not_still(self):
        self.st.st = "stalled"
        with self.assertRaises(FrameTimeout) as cm:
            self.dev.wait_still(BOX, quiet=0.2, timeout=1.0)
        self.assertEqual(cm.exception.state["state"], "stalled")

    def test_short_silence_is_waited_out(self):
        """Regression (real device, 2026-12-18): serve-web flags 'offline' for a moment when a stream session
        restarts (another reader joining); wait_still raised at once. It waits; frames resume; it returns."""
        self.st.st = "stalled"

        def back():
            time.sleep(0.5)
            self.st.st = "live"
            self.st.publish(frame_of(picture(1, 60)))
        threading.Thread(target=back, daemon=True).start()
        t0 = time.monotonic()
        f = self.dev.wait_still(BOX, quiet=0.2, timeout=3)
        self.assertGreater(time.monotonic() - t0, 0.45)
        self.assertEqual(f.seq, 2)

    def test_turn_is_handled_before_the_old_area_is_read(self):
        portrait = np.full((W, H), 120, np.uint8)
        self.feed([frame_of(portrait)])
        with self.assertRaises(RegionError):
            self.dev.wait_still((450, 100, 600, 200), quiet=0.5, timeout=2)

    def test_turn_counts_as_movement(self):
        self.feed([frame_of(picture(1, 60), rotation=180)], every=0.1)
        t0 = time.monotonic()
        f = self.dev.wait_still(BOX, quiet=0.3, timeout=3)
        self.assertEqual(f.rotation, 180)
        self.assertGreater(time.monotonic() - t0, 0.35)


class SessionReset(unittest.TestCase):
    def test_reset_on_the_same_connection_invalidates_old_positions(self):
        """serve-web restarts its session (type 2) on the same TCP connection, same size: a new epoch before the
        next frame; a position from before is refused (0 touches), even for the same pixels."""
        from test_live import FakeServeWeb, aus
        a = aus()
        fake = FakeServeWeb([(0, a[0], 0.0), (4, b'{"rotation": 90}', 0.05), (2, a[1], 0.1)])
        d = Device.connect(read_only=False, port=fake.port, _server=fake, timeout=10, hid="web")
        try:
            old = d.latest()
            self.assertTrue(old.fresh)
            fake.push(2, a[1])                                               # same picture, new session
            f = d.wait_frame(old, timeout=3)
            self.assertEqual(f.epoch, old.epoch + 1)
            self.assertEqual(f.size, old.size)
            self.assertEqual(d.stats()["session_resets"], 1)
            with self.assertRaises(StaleFrame):
                d.tap(5, 5, frame=old)
            twin = Frame(seq=f.seq, t_recv=f.t_recv, t_decoded=f.t_decoded, wall=f.wall, key=True,
                         rotation=f.rotation, display=f.display, epoch=old.epoch, origin=f.origin, _av=f._av)
            with self.assertRaises(StaleFrame):
                d.tap(5, 5, frame=twin)                                      # same pixels, same number, old epoch
            self.assertEqual([p for p in fake.posts if p[0] == "/touch" and p[1].get("x") != 0], [])
            d.tap(5, 5, frame=f)
            self.assertEqual(len([p for p in fake.posts if p[0] == "/touch" and p[1].get("x") != 0]), 2)
        finally:
            d.close()
            fake.close()


if __name__ == "__main__":
    unittest.main()
