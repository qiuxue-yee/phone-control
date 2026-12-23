"""Offline tests of phone_control (frames, stream, control, vision, `live` CLI). No device, no key, no network:
a fake serve-web on 127.0.0.1 streams a real HEVC bitstream made here with libx265 and records input requests."""
import json
import socket
import sys
import tempfile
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

import av  # noqa: E402
from PIL import Image  # noqa: E402

from phone_control import (Cancelled, ControlError, Device, FrameTimeout, ReadOnlyError,  # noqa: E402
                           StaleFrame)
from phone_control import cli as live_cli  # noqa: E402
from phone_control import vision  # noqa: E402
from phone_control.frame import Frame, diff_score  # noqa: E402
from phone_control.stream import Stream  # noqa: E402

DW, DH = 120, 180          # native panel (portrait), coded 128 x 192 (padded like the real encoder)
CW, CH = 128, 192


def native_rgb(marker=None, base=(40, 60, 200)):
    a = np.zeros((CH, CW, 3), np.uint8)
    a[:DH, :DW] = base
    a[:DH // 2, :DW // 2] = (220, 40, 40)            # top-left quadrant red: shows which way it turned
    if marker:
        x0, y0, x1, y1 = marker
        a[y0:y1, x0:x1] = (250, 250, 250)
    return a


def av_frame(rgb):
    return av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")


def make_frame(rot=0, marker=(10, 20, 30, 40), seq=1, rgb=None):
    return Frame(seq=seq, t_recv=time.monotonic(), t_decoded=time.monotonic(), wall=time.time(), key=True,
                 rotation=rot, display=(DW, DH), _av=av_frame(native_rgb(marker) if rgb is None else rgb))


def expected_visible(rot, marker=(10, 20, 30, 40)):
    img = Image.fromarray(native_rgb(marker)[:DH, :DW])
    op = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}.get(rot)
    return img.transpose(op) if op is not None else img


def mad(a, b) -> float:
    return float(np.abs(np.asarray(a, np.int16) - np.asarray(b, np.int16)).mean())


class FrameGeometry(unittest.TestCase):
    def test_every_rotation_picture_crop_and_mapping(self):
        from phone_control.service import base as phone
        for rot in (0, 90, 180, 270):
            f = make_frame(rot)
            exp = expected_visible(rot)
            self.assertEqual(f.size, exp.size, rot)
            self.assertLess(mad(f.image(), exp), 6, rot)
            box = (5, 8, min(f.size[0], 60), min(f.size[1], 70))
            g = make_frame(rot)                       # crop before any whole-frame conversion (native path)
            self.assertEqual(g.crop(box).size, (box[2] - box[0], box[3] - box[1]))
            self.assertLess(mad(g.crop(box), exp.crop(box)), 8, rot)
            # the marker's native centre lands where from_device says, and maps back
            mx, my = f.from_device(20 / DW, 30 / DH)
            self.assertGreater(min(f.image().getpixel((mx, my))), 200, (rot, mx, my))
            nx, ny = f.to_device(mx, my)
            self.assertAlmostEqual(nx, 20 / DW, delta=1.5 / DW)
            self.assertAlmostEqual(ny, 30 / DH, delta=1.5 / DH)
            name = {0: "rot0", 90: "rot90", 180: "rot180", 270: "rot270"}[rot]
            W, H = f.size
            for (x, y) in ((0, 0), (W - 1, 0), (W // 3, H // 2)):
                ex = phone._TO_NATIVE[name]((x + 0.5) / W, (y + 0.5) / H)   # the service's verified rule
                got = f.to_device(x, y)
                self.assertAlmostEqual(got[0], ex[0], places=6)
                self.assertAlmostEqual(got[1], ex[1], places=6)

    def test_box_rules(self):
        f = make_frame(270)
        W, H = f.size
        self.assertEqual(f.crop((0, 0, W, H)).size, (W, H))         # right / bottom edges excluded
        for bad in ((-1, 0, 10, 10), (0, 0, W + 1, 10), (10, 10, 10, 20)):
            with self.assertRaises(ValueError):
                f.crop(bad)

    def test_region_change_inside_vs_outside(self):
        a = make_frame(90, marker=None)
        b = make_frame(90, marker=(10, 20, 30, 40))
        mx, my = a.from_device(20 / DW, 30 / DH)
        inside = (max(0, mx - 15), max(0, my - 15), mx + 15, my + 15)
        outside = (a.size[0] - 40, a.size[1] - 40, a.size[0], a.size[1])
        self.assertGreater(diff_score(a.luma(inside, 4), b.luma(inside, 4)), 0.2)
        self.assertEqual(diff_score(a.luma(outside, 4), b.luma(outside, 4)), 0.0)

    def test_degraded_frame_is_detected_and_stretched(self):
        rgb = np.full((CH, CW, 3), 128, np.uint8)                   # flat grey padding (Y = U = V = 128)
        small = np.asarray(Image.fromarray(native_rgb()[:DH, :DW]).resize((DW // 2, DH // 2)))
        rgb[:DH // 2, :DW // 2] = small
        f = make_frame(0, rgb=rgb)
        self.assertTrue(f.degraded)
        self.assertEqual(f.image().size, (DW, DH))
        self.assertEqual(f.luma(block=4).shape, make_frame(0).luma(block=4).shape)
        self.assertFalse(make_frame(0).degraded)


# ---------------------------------------------------------------------------------------------- fake serve-web
def hevc_access_units(colors_markers):
    """Encode pictures with libx265 (all keyframes) -> list of length-prefixed NAL access units."""
    enc = av.CodecContext.create("libx265", "w")
    enc.width, enc.height, enc.pix_fmt = CW, CH, "yuv420p"
    enc.time_base = __import__("fractions").Fraction(1, 30)
    enc.options = {"x265-params": "keyint=1:log-level=none:repeat-headers=1", "preset": "ultrafast",
                   "tune": "zerolatency"}
    out = []
    for i, (base, marker) in enumerate(colors_markers):
        fr = av_frame(native_rgb(marker, base))
        fr.pts = i
        for pkt in enc.encode(fr):
            out.append(bytes(pkt))
    for pkt in enc.encode(None):
        out.append(bytes(pkt))
    aus = []
    for annexb in out:
        nals, i = [], 0
        parts = annexb.split(b"\x00\x00\x01")
        for p in parts[1:]:
            p = p[:-1] if p.endswith(b"\x00") else p
            nals.append(len(p).to_bytes(4, "big") + p)
        aus.append(b"".join(nals))
    return aus


def msg(typ, payload: bytes) -> bytes:
    return (len(payload) + 1).to_bytes(4, "big") + bytes([typ]) + payload


class FakeServeWeb:
    """GET /codec, GET /stream.bin (scripted messages), POST /touch /key /button /clipboard (recorded)."""

    def __init__(self, script, rotation=0):
        self.script, self.rotation = script, rotation
        self.posts, self.drop_next = [], False
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.release_called = False
        self.owned = False
        self.serial = None
        self.stream_conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    # the Server interface Stream uses
    def ensure(self, timeout=30, launch=True):
        return "attached"

    def release(self):
        self.release_called = True
        return "left running (test)"

    def push(self, typ, payload):
        for c in list(self.stream_conns):
            m = msg(typ, payload)
            try:
                c.sendall(f"{len(m):x}\r\n".encode() + m + b"\r\n")
            except OSError:
                pass

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        f = c.makefile("rb")
        while True:
            line = f.readline()
            if not line:
                c.close()
                return
            method, path = line.split()[:2]
            headers = {}
            while True:
                h = f.readline()
                if h in (b"\r\n", b""):
                    break
                k, _, v = h.decode().partition(":")
                headers[k.strip().lower()] = v.strip()
            body = f.read(int(headers.get("content-length", 0) or 0))
            if path == b"/codec":
                data = json.dumps({"codec": "hev1", "description": "",
                                   "display": {"width": DW, "height": DH, "rotation": self.rotation}}).encode()
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(data) + data)
                c.close()
                return
            if path == b"/stream.bin":
                c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                self.stream_conns.append(c)
                for typ, payload, pause in self.script:
                    time.sleep(pause)
                    m = msg(typ, payload)
                    c.sendall(f"{len(m):x}\r\n".encode() + m + b"\r\n")
                return                                   # keep the connection open (a still screen)
            if method == b"POST":
                if self.drop_next:
                    self.drop_next = False
                    self.posts.append((path.decode(), json.loads(body), "dropped"))
                    c.close()
                    return
                self.posts.append((path.decode(), json.loads(body)))
                close = path == b"/clipboard"
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: "
                          + (b"close" if close else b"keep-alive") + b"\r\n\r\nok")
                if close:
                    c.close()
                    return

    def drop_streams(self):
        """Cut every /stream.bin connection (the reader reconnects and gets the script again)."""
        conns, self.stream_conns = self.stream_conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass

    def close(self):
        self.sock.close()
        for c in self.stream_conns:
            try:
                c.close()
            except OSError:
                pass


AUS = None


def aus():
    global AUS
    if AUS is None:
        AUS = hevc_access_units([((200, 40, 40), None), ((40, 60, 200), None), ((40, 60, 200), (10, 20, 30, 40))])
    return AUS


class StreamAndControl(unittest.TestCase):
    def setUp(self):
        a = aus()
        # cached (old) keyframe, rotation update, then the keyframe asked for this reader, then a change
        self.fake = FakeServeWeb([(0, a[0], 0.0), (4, b'{"rotation": 90}', 0.05), (2, a[1], 0.1), (1, a[2], 0.3)])
        self.devs = []

    def tearDown(self):
        for d in self.devs:
            d.close()
        self.fake.close()

    def connect(self, read_only=False, fresh=True):
        d = Device.connect(read_only=read_only, port=self.fake.port, fresh=fresh, _server=self.fake, timeout=10,
                           hid="web")
        self.devs.append(d)
        return d

    def touches(self):
        return [p for p in self.fake.posts if p[0] == "/touch" and p[1].get("x") != 0]

    def test_cached_keyframe_is_marked_stale_until_the_fresh_one(self):
        d = self.connect(read_only=True, fresh=False)
        first = d.latest()
        self.assertFalse(first.fresh)                   # serve-web's cached keyframe: maybe old
        f = d.wait_frame(first, timeout=3)
        while not f.fresh:
            f = d.wait_frame(f, timeout=3)
        self.assertTrue(f.fresh)
        self.assertEqual(f.rotation, 90)
        self.assertEqual(f.size, (DH, DW))

    def test_fresh_connect_states_and_timeouts(self):
        d = self.connect(read_only=True)
        self.assertTrue(d.latest().fresh)
        last = d.wait_change(None, since=d.latest(), timeout=3)        # the white marker appears
        self.assertGreater(last.seq, 1)
        self.fake.push(5, b'{"online": false}')
        time.sleep(0.2)
        with self.assertRaises(FrameTimeout) as cm:
            d.wait_frame(timeout=0.3)
        self.assertEqual(cm.exception.state["state"], "stalled")
        self.fake.push(5, b'{"online": true}')
        time.sleep(0.2)
        with self.assertRaises(FrameTimeout) as cm:
            d.wait_frame(timeout=0.3)
        self.assertEqual(cm.exception.state["state"], "still")
        d.close()
        self.assertTrue(self.fake.release_called)

    def test_frames_skips_instead_of_queueing(self):
        d = self.connect(read_only=True)
        it = d.frames(timeout=3)
        f1 = next(it)
        time.sleep(0.6)                                  # busy caller: more frames came meanwhile
        f2 = next(it)
        self.assertGreaterEqual(f2.seq, f1.seq + 1)
        self.assertIs(f2, d.latest())

    def test_read_only_refuses_gestures(self):
        d = self.connect(read_only=True)
        with self.assertRaises(ReadOnlyError):
            d.tap(10, 10)
        self.assertEqual(self.fake.posts, [])

    def test_tap_sends_once_at_the_mapped_point(self):
        d = self.connect()
        d.wait_change(None, since=d.latest(), timeout=3)
        f = d.latest()
        a = d.tap(50, 30, frame=f)
        t = self.touches()
        self.assertEqual([p[1]["type"] for p in t], ["contact", "release"])
        nx, ny = f.to_device(50, 30)
        self.assertEqual((t[0][1]["x"], t[0][1]["y"]), (round(nx * 65535), round(ny * 65535)))
        self.assertLess(a.submit_ms, 200)

    def test_stale_frames_are_refused(self):
        d = self.connect()
        before = d.latest()                              # fresh blue frame, no marker yet
        d.wait_change(None, since=before, timeout=3)     # marker now on screen
        mx, my = before.from_device(20 / DW, 30 / DH)
        with self.assertRaises(StaleFrame):
            d.tap(mx, my, frame=before)                  # the picture under the point changed
        turned = make_frame(0)
        with self.assertRaises(StaleFrame):
            d.tap(5, 5, frame=turned)                    # other orientation
        self.assertEqual(self.touches(), [])
        d.tap(before.size[0] - 10, before.size[1] - 10, frame=before)   # unchanged spot: allowed
        self.assertEqual(len(self.touches()), 2)

    def test_wait_still_and_observe_during_gesture(self):
        d = self.connect()
        f = d.wait_still(quiet=0.2, timeout=8)               # the scripted marker appears, then nothing moves
        self.assertGreaterEqual(time.monotonic() - f.t_recv, 0.0)
        self.assertEqual(d.changed(None, f, d.latest()), 0.0)
        a = d.tap(30, 30, observe=True, timeout=0.3)          # watched while sending; only later frames count
        if a.result_ms is None:
            self.assertIn("state", a.info["observe"])
        else:
            self.assertGreater(a.after.t_recv, a.t_sent)

    def test_frame_from_image(self):
        img = Image.new("RGB", (300, 200), (10, 20, 30))
        img.paste((250, 250, 250), (100, 50, 200, 150))
        f = Frame.from_image(img)
        self.assertEqual((f.size, f.source), ((300, 200), "image"))
        self.assertEqual(f.crop((100, 50, 200, 150)).getpixel((5, 5)), (250, 250, 250))
        self.assertEqual(f.to_device(150, 100), (150.5 / 300, 100.5 / 200))

    def test_indigo_transport(self):
        """Touches and buttons over Indigo (one event per call, on its loop); keys stay on serve-web."""
        import asyncio
        from phone_control.hid import IndigoHID
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True).start()
        sent = []

        class FakeIndigo:
            async def send_digitizer(self, x, y, ev):
                sent.append(("dig", ev, round(x, 4), round(y, 4)))

            async def send_button(self, page, code, state):
                sent.append(("btn", code, state))
        d = Device(Stream(None, port=self.fake.port, launch=False, server=self.fake).start(timeout=10),
                   read_only=False, hid=IndigoHID(loop, FakeIndigo()))
        try:
            a = d.tap(40, 50)
            self.assertEqual(a.via, "indigo")
            self.assertEqual([e[1] for e in sent], [0, 2])          # start, end
            nx, ny = d.latest().to_device(40, 50)
            self.assertEqual(sent[0][2:], (round(nx, 4), round(ny, 4)))
            sent.clear()
            d.swipe(10, 10, 60, 60, duration=0.1)
            kinds = [e[1] for e in sent]
            self.assertEqual((kinds[0], kinds[-1]), (0, 2))
            self.assertTrue(all(k == 1 for k in kinds[1:-1]) and len(kinds) >= 8)
            sent.clear()
            d.home()
            self.assertEqual([e[2] for e in sent], [1, 2])          # down, up
            self.assertEqual(self.touches(), [])                    # nothing over serve-web
            d.key("enter")
            self.assertTrue(any(p[0] == "/key" for p in self.fake.posts))
        finally:
            d.close()
            loop.call_soon_threadsafe(loop.stop)

    def test_unknown_outcome_is_not_repeated(self):
        d = self.connect()
        self.fake.drop_next = True
        with self.assertRaises(ControlError):
            d.tap(20, 20)
        self.assertEqual(len([p for p in self.fake.posts if p[0] == "/touch" and p[1].get("x") != 0]), 1)
        d.tap(20, 20)                                    # a new request on a new connection works
        self.assertEqual([p[1]["type"] for p in self.touches()][-2:], ["contact", "release"])

    def test_cancel_lifts_the_finger(self):
        d = self.connect()
        threading.Timer(0.15, d.cancel).start()
        with self.assertRaises(Cancelled):
            d.long_press(20, 20, seconds=3)
        self.assertEqual([p[1]["type"] for p in self.touches()], ["contact", "release"])

    def test_stalled_device_gets_nothing(self):
        d = self.connect()
        self.fake.push(5, b'{"online": false}')
        time.sleep(0.2)
        n = len(self.fake.posts)
        with self.assertRaises(ControlError):
            d.tap(20, 20)
        self.assertEqual(len(self.fake.posts), n)

    def test_type_text_pastes_without_logging_text(self):
        d = self.connect()
        a = d.type_text("你好 phone")
        paths = [p[0] for p in self.fake.posts]
        self.assertIn("/clipboard", paths)
        self.assertEqual(self.fake.posts[paths.index("/clipboard")][1], {"text": "你好 phone"})
        self.assertNotIn("你好", json.dumps(a.info, ensure_ascii=False))
        with self.assertRaises(ValueError):
            d.type_text("你好", keys=True)

    def test_live_cli_shot_guard_and_danger(self):
        d = self.connect()
        d.wait_change(None, since=d.latest(), timeout=3)
        with tempfile.TemporaryDirectory() as tmp:
            out = live_cli.run(d, ["shot", "--out", str(Path(tmp) / "s.png")], ctx := {})
            self.assertTrue(Path(out["path"]).exists())
            self.assertEqual(out["screen"], [DH, DW])
        ctx["ocr"] = lambda img: [{"text": "删除", "x": 0.5, "y": 0.5, "w": 0.9, "h": 0.9}]
        r = live_cli.run(d, ["tap", "40", "40"], ctx)
        self.assertIn("blocked", r)
        self.assertEqual(self.touches(), [])
        ctx["ocr"] = lambda img: []
        r = live_cli.run(d, ["tap", "40", "40", "--no-wait"], ctx)
        self.assertEqual(r["sent"], "tap")


class OriginalFrame(unittest.TestCase):
    """Coordinates are checked against the frame they were read from, right before sending (after any queue)."""

    def setUp(self):
        a = aus()
        # no scripted change: the tests push the marker frame (a[2]) themselves
        self.fake = FakeServeWeb([(0, a[0], 0.0), (4, b'{"rotation": 90}', 0.05), (2, a[1], 0.1)])
        self.devs = []

    def tearDown(self):
        for d in self.devs:
            d.close()
        self.fake.close()

    def connect(self, read_only=False):
        d = Device.connect(read_only=read_only, port=self.fake.port, _server=self.fake, timeout=10, hid="web")
        self.devs.append(d)
        return d

    def touches(self):
        return [p for p in self.fake.posts if p[0] == "/touch" and p[1].get("x") != 0]

    def marker_point(self, f):
        return f.from_device(20 / DW, 30 / DH)          # centre of where the white marker will appear

    def push_marker(self, d):
        base = d.latest()
        self.fake.push(1, aus()[2])
        return d.wait_frame(base, timeout=3)

    def test_newer_seq_same_target_taps_once(self):
        d = self.connect()
        f = d.latest()
        self.fake.push(1, aus()[1])                       # same picture again: only the frame number grows
        g = d.wait_frame(f, timeout=3)
        self.assertGreater(g.seq, f.seq)
        a = d.tap(*self.marker_point(f), frame=f)
        self.assertEqual([p[1]["type"] for p in self.touches()], ["contact", "release"])
        self.assertEqual(a.kind, "tap")

    def test_reconnect_invalidates_old_frames(self):
        d = self.connect()
        old = d.latest()
        self.fake.drop_streams()
        deadline = time.monotonic() + 5
        while d.state()["state"] != "reconnecting" and time.monotonic() < deadline:
            time.sleep(0.01)
        with self.assertRaises((ControlError, StaleFrame)):
            d.tap(5, 5, frame=old)                        # while reconnecting: nothing is sent
        f = d.latest()
        while not (f.fresh and f.epoch == old.epoch + 1):
            f = d.wait_frame(f, timeout=5)                # back, and the current picture is confirmed fresh
        with self.assertRaises(StaleFrame):
            d.tap(5, 5, frame=old)                        # same picture, but from before the reconnect
        self.assertEqual(self.touches(), [])
        d.tap(5, 5, frame=f)                              # a frame read after recovery works
        self.assertEqual(len(self.touches()), 2)

    def test_frame_of_another_stream_or_image_is_refused(self):
        d = self.connect()
        other = Stream(None, port=self.fake.port, launch=False, server=self.fake).start(timeout=10)
        try:
            g = other.latest()
            with self.assertRaises(StaleFrame):
                d.tap(5, 5, frame=g)
        finally:
            other.close()
        with self.assertRaises(StaleFrame):
            d.tap(5, 5, frame=Frame.from_image(Image.new("RGB", d.latest().size)))
        self.assertEqual(self.touches(), [])

    def test_check_happens_after_the_queue(self):
        """A tap queued behind a long gesture is checked against the screen when its turn comes."""
        d = self.connect()
        f = d.latest()
        x, y = self.marker_point(f)
        res = {}
        hold = threading.Thread(target=lambda: d.long_press(5, 5, seconds=0.8))
        hold.start()
        time.sleep(0.1)

        def queued():
            try:
                res["a"] = d.tap(x, y, frame=f)
            except Exception as e:  # noqa: BLE001
                res["e"] = e
        t = threading.Thread(target=queued)
        t.start()
        time.sleep(0.1)
        self.push_marker(d)                               # the target changes while the tap waits its turn
        hold.join(3)
        t.join(3)
        self.assertIsInstance(res.get("e"), StaleFrame)
        self.assertEqual([p[1]["type"] for p in self.touches()], ["contact", "release"])   # only the long press

    def test_cancel_drops_queued_gestures_and_lifts_the_finger(self):
        d = self.connect()
        errs = []

        def run(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                errs.append(type(e).__name__)
        ts = [threading.Thread(target=run, args=(lambda: d.long_press(5, 5, seconds=3),))]
        ts[0].start()
        time.sleep(0.1)
        for xy in ((30, 30), (40, 40)):
            ts.append(threading.Thread(target=run, args=(lambda xy=xy: d.tap(*xy),)))
            ts[-1].start()
        time.sleep(0.1)
        t0 = time.monotonic()
        d.cancel()
        for t in ts:
            t.join(3)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(sorted(errs), ["Cancelled"] * 3)
        self.assertEqual([p[1]["type"] for p in self.touches()], ["contact", "release"])   # held finger lifted
        d.tap(50, 50)                                     # the next instruction runs normally
        self.assertEqual(len(self.touches()), 4)

    def test_cancel_stops_waits_but_not_reading(self):
        d = self.connect()
        res = {}

        def wait():
            try:
                d.wait_change(None, timeout=5)
            except Exception as e:  # noqa: BLE001
                res["e"] = e
        t = threading.Thread(target=wait)
        t.start()
        time.sleep(0.1)
        d.cancel()
        t.join(1)
        self.assertIsInstance(res.get("e"), Cancelled)
        self.assertIsNotNone(d.latest())                  # reading is not affected
        ev = d.cancel_event()
        self.assertFalse(ev.is_set())
        d.cancel()
        self.assertTrue(ev.is_set())

    # ---- the same through `phone live` (cli.run keeps reference frames by number) --------------------------
    def test_cli_tap_checks_its_own_frame_not_the_newest_shot(self):
        d = self.connect()
        ctx = {"ocr": lambda img: []}
        with tempfile.TemporaryDirectory() as tmp:
            mine = live_cli.run(d, ["shot", "--out", str(Path(tmp) / "a.png")], ctx)["frame"]
            self.push_marker(d)
            live_cli.run(d, ["shot", "--out", str(Path(tmp) / "b.png")], ctx)   # another caller's newer shot
        x, y = self.marker_point(d.latest())
        r = live_cli.run(d, ["tap", str(x), str(y), "--frame", str(mine), "--no-wait"], ctx)
        self.assertIn("not sent", r.get("error", ""))
        r = live_cli.run(d, ["tap", "5", "5", "--frame", "99999", "--no-wait"], ctx)
        self.assertIn("is not known here", r.get("error", ""))
        self.assertEqual(self.touches(), [])
        r = live_cli.run(d, ["tap", "5", "5", "--frame", str(mine), "--no-wait"], ctx)   # unchanged spot
        self.assertEqual((r["sent"], r["checked_against"]), ("tap", mine))
        r = live_cli.run(d, ["scroll", "down", "--settle"], ctx)          # explicit gesture: no frame needed
        self.assertEqual(r["sent"], "swipe")
        self.assertIn("settled_ms", r)

    def _fake_vision(self, delay, reply):
        from phone_control import budget as ledger_mod     # the ledger and key reader vision.locate uses
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "usage.json"
        orig = (ledger_mod.Ledger, ledger_mod.read_key, vision._http)

        class U(orig[0]):
            def __init__(self, p=path):
                super().__init__(p)
        calls = []

        def http(body, key, timeout):
            calls.append(time.monotonic())
            time.sleep(delay)
            return {"choices": [{"message": {"content": reply}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 12}}
        ledger_mod.Ledger, ledger_mod.read_key, vision._http = U, (lambda: "test-key"), http

        def undo():
            ledger_mod.Ledger, ledger_mod.read_key, vision._http = orig
        self.addCleanup(undo)
        return path, calls

    def test_cli_locate_cancel_drops_the_late_answer(self):
        d = self.connect()
        ledger, calls = self._fake_vision(0.8, '{"found": true, "x": 500, "y": 500}')
        ctx = {"ocr": lambda img: []}
        res = {}
        t = threading.Thread(target=lambda: res.update(r=live_cli.run(d, ["locate", "目标", "--tap"], ctx)))
        t.start()
        time.sleep(0.2)
        t0 = time.monotonic()
        d.cancel()
        t.join(2)
        self.assertLess(time.monotonic() - t0, 0.3)       # the caller is free at once
        self.assertEqual(res["r"]["reason"], "cancelled")
        time.sleep(0.9)                                   # the request itself finishes in the background...
        self.assertEqual(self.touches(), [])              # ...and its late answer is never tapped
        self.assertIn("vision.locate", ledger.read_text(encoding="utf-8"))   # but it is billed
        r = live_cli.run(d, ["locate", "目标", "--tap", "--no-wait"], ctx)   # next instruction works
        self.assertTrue(r["found"])
        self.assertEqual((r["tap"]["sent"], r["tap"]["checked_against"]), ("tap", r["frame"]))
        self.assertEqual(len(self.touches()), 2)
        self.assertEqual(len(calls), 2)

    def test_cli_locate_tap_refused_when_the_target_moved_meanwhile(self):
        d = self.connect()
        f = d.latest()
        mx, my = self.marker_point(f)
        W, H = f.size
        reply = json.dumps({"found": True, "x": round(mx * 999 / (W - 1)), "y": round(my * 999 / (H - 1))})
        self._fake_vision(0.5, reply)
        res = {}
        t = threading.Thread(target=lambda: res.update(r=live_cli.run(d, ["locate", "目标", "--tap"], {})))
        t.start()
        time.sleep(0.15)
        self.push_marker(d)                               # the page changes while the model is thinking
        t.join(3)
        self.assertTrue(res["r"]["found"])
        self.assertIn("not sent", res["r"]["error"])
        self.assertEqual(self.touches(), [])


class TwoPrograms(unittest.TestCase):
    def test_one_reader_leaving_does_not_stop_the_other(self):
        a = aus()
        fake = FakeServeWeb([(0, a[0], 0.0), (2, a[1], 0.05)])
        try:
            r1 = Device.connect(read_only=True, port=fake.port, _server=fake, timeout=10)
            r2 = Device.connect(read_only=True, port=fake.port, _server=fake, timeout=10)
            def slow():
                try:
                    for _ in r1.frames(timeout=3):
                        time.sleep(0.5)
                except FrameTimeout:
                    pass                                  # closed below
            busy = threading.Thread(target=slow, daemon=True)
            busy.start()                                  # a slow reader: busy between frames
            s2 = r2.latest().seq
            fake.push(1, a[2])
            self.assertGreater(r2.wait_frame(s2, timeout=3).seq, s2)
            r1.close()                                    # the other program exits (Ctrl+C runs the same close)
            s2 = r2.latest().seq
            fake.push(1, a[1])
            self.assertGreater(r2.wait_frame(s2, timeout=3).seq, s2)
            self.assertEqual(r2.state()["state"], "live")
            r2.close()
        finally:
            fake.close()


class Vision(unittest.TestCase):
    def setUp(self):
        from phone_control import budget
        self.tmp = tempfile.TemporaryDirectory()
        self.usage = budget.Ledger(Path(self.tmp.name) / "usage.json")
        self.frame = make_frame(270)
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, reply, finish="stop"):
        def go(body, key, timeout):
            self.calls.append(body)
            return {"choices": [{"message": {"content": reply}, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 1100, "completion_tokens": 20}}
        return go

    def loc(self, reply="", **kw):
        kw.setdefault("key", lambda: "test-key")
        kw.setdefault("usage", self.usage)
        return vision.locate(self.frame, kw.pop("target", "蓝色圆形"), post=self.post(reply, kw.pop("finish", "stop")),
                             **kw)

    def test_no_key_sends_nothing(self):
        r = self.loc('{"found": true, "x": 1, "y": 1}', key=lambda: None)
        self.assertEqual((r.found, r.reason), (False, "no_key"))
        self.assertEqual(self.calls, [])

    def test_coordinates_map_back_into_the_region(self):
        box = (10, 20, 110, 70)
        r = self.loc('```json\n{"found": true, "x": 999, "y": 0}\n```', region=box)
        self.assertTrue(r.found)
        self.assertEqual((r.x, r.y), (109, 20))
        r = self.loc('{"found": true, "x": 500, "y": 500}', region=box)
        self.assertEqual((r.x, r.y), (10 + round(500 * 99 / 999), 20 + round(500 * 49 / 999)))
        self.assertEqual(r.frame, self.frame.seq)
        body = self.calls[-1]
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertTrue(body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_not_found_and_bad_replies(self):
        self.assertEqual(self.loc('{"found": false}').reason, "not_found")
        for bad in ("left top", '{"found": true, "x": 1200, "y": 5}', '{"found": "yes"}',
                    '{"found": true, "x": "a", "y": 1}', '[1, 2]'):
            r = self.loc(bad)
            self.assertEqual((r.found, r.reason), (False, "bad_reply"), bad)
        self.assertEqual(self.loc('{"found": true, "x": 1', finish="length").reason, "bad_reply")

    def test_budget_and_ledger(self):
        from phone_control import budget
        tight = budget.Ledger(Path(self.tmp.name) / "tight.json")
        tight.d["day_cap_cny"] = 0.001
        r = self.loc('{"found": true, "x": 1, "y": 1}', usage=tight)
        self.assertEqual(r.reason, "budget")
        self.assertEqual(self.calls, [])
        self.loc('{"found": true, "x": 1, "y": 1}')
        text = (Path(self.tmp.name) / "usage.json").read_text(encoding="utf-8")
        self.assertIn("vision.locate", text)
        self.assertNotIn("base64", text)
        self.assertNotIn("test-key", text)
        self.assertNotIn("蓝色", text)

    def test_cancelled_answer_is_dropped(self):
        ev = threading.Event()
        ev.set()
        r = self.loc('{"found": true, "x": 1, "y": 1}', cancel=ev)
        self.assertEqual((r.found, r.reason), (False, "cancelled"))

    def test_worst_case_reserves_the_whole_image(self):
        self.assertGreater(vision.worst_cny("x"), (vision.IMAGE_TOKENS * 2.2 + 128 * 8.7) / 1e6)


class ServerRules(unittest.TestCase):
    def test_command_line_parsing(self):
        from phone_control import _server
        cmd = ["python.exe", "-m", "pymobiledevice3", "developer", "core-device", "display", "serve-web",
               "--http-port", "8766", "--udid", "ABC"]
        self.assertTrue(_server._is_serve_web(cmd))
        self.assertFalse(_server._is_serve_web(["python.exe", "phone.py", "serve"]))
        self.assertEqual(_server.served_udid(cmd), "ABC")


if __name__ == "__main__":
    unittest.main()
