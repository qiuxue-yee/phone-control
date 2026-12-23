"""`live shot` files and frame references (phase 5, D), no device: every request gets its own file (written whole,
then moved into place), automatic files are capped at 16 / 15 minutes, a reference is a random number kept with
a light copy of its frame, and numbers from another or a restarted service are refused, never mapped to the
newest picture. Automatic files go to a temporary folder here, never to the project's logs."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image  # noqa: E402

from phone_control import Device, StaleFrame  # noqa: E402
from phone_control import cli as live_cli  # noqa: E402
from test_service import RecHID  # noqa: E402
from test_watch import FakeStream, frame_of, number_in, picture, BOX  # noqa: E402


class Shots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "shots"
        self.dir.mkdir()
        self._shot_dir = live_cli.shot_dir
        live_cli.shot_dir = lambda: self.dir
        self.st = FakeStream()
        self.st.port = 50000 + os.getpid() % 10000
        self.hid = RecHID()
        self.dev = Device(self.st, read_only=False, own_stream=False, hid=self.hid)
        self.n = 0

    def tearDown(self):
        live_cli.shot_dir = self._shot_dir
        self.dev.close()
        self.tmp.cleanup()

    def new_frame(self):
        self.n += 1
        return self.st.publish(frame_of(picture(self.n, 60 + self.n % 2 * 100)))

    def shot(self, ctx, *extra):
        return live_cli.run(self.dev, ["shot", "--no-grid", *extra], ctx)

    def test_interleaved_requests_get_their_own_files(self):
        """Two programs take shots in turn on one service: each path holds its own frame, read whenever."""
        ctx = {}
        mine = []
        for i in range(6):
            f = self.new_frame()
            r = self.shot(ctx, *map(str, BOX))
            mine.append((r, f.seq))
        paths = [r["path"] for r, _ in mine]
        self.assertEqual(len(set(paths)), 6)                               # a new file per request
        time.sleep(0.2)                                                    # read late, after the others
        for r, seq in mine:
            self.assertEqual(r["seq"], seq)
            with Image.open(r["path"]) as im:
                self.assertEqual(number_in(im), seq)                       # the file shows its own frame
            self.assertEqual(r["box"], list(BOX))
        self.assertEqual(list(self.dir.glob("*.tmp")), [])                 # no half-written files left

    def test_same_frame_two_crops_two_files_with_their_own_pixels(self):
        """Two requests on one frame with different boxes: separate files and references, each with the pixels of
        its own box (checked by content, not by path)."""
        ctx = {}
        f = self.new_frame()
        a = self.shot(ctx, *map(str, BOX))
        b = self.shot(ctx, "0", "0", "80", "60")                         # outside BOX: the plain background
        self.assertEqual((a["seq"], b["seq"]), (f.seq, f.seq))
        self.assertNotEqual(a["path"], b["path"])
        self.assertNotEqual(a["frame"], b["frame"])
        with Image.open(a["path"]) as ia, Image.open(b["path"]) as ib:
            self.assertEqual(number_in(ia), f.seq)
            self.assertEqual(ib.size, (80, 60))
            lo, hi = ib.convert("L").getextrema()
            self.assertEqual(lo, hi)                                      # one plain background, no number blocks

    def test_parallel_writers_never_expose_half_files(self):
        ctx_a, ctx_b = {}, {}
        self.new_frame()
        errors = []

        def go(ctx):
            try:
                for _ in range(10):
                    r = self.shot(ctx)
                    with Image.open(r["path"]) as im:
                        im.load()
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=go, args=(c,)) for c in (ctx_a, ctx_b)]
        [t.start() for t in ts]
        [t.join(30) for t in ts]
        self.assertEqual(errors, [])
        self.assertLessEqual(len(list(self.dir.glob("shot-*.png"))), live_cli.KEEP_SHOTS)

    def test_out_path_is_kept_as_given_and_never_cleaned(self):
        self.new_frame()
        out = Path(self.tmp.name) / "live.png"                              # the old fixed-name usage
        r = self.shot({}, "--out", str(out))
        self.assertEqual(Path(r["path"]), out)
        for _ in range(20):
            self.shot({})
        self.assertTrue(out.exists())

    def test_legacy_live_png_follows_the_newest_automatic_shot(self):
        d = Path(self.tmp.name) / "logs" / "live-shots"
        d.mkdir(parents=True)
        live_cli.shot_dir = lambda: d
        for _ in range(3):
            self.new_frame()
            r = self.shot({})
            legacy = d.parent / "live.png"
            self.assertEqual(legacy.read_bytes(), Path(r["path"]).read_bytes())
        for _ in range(20):
            self.shot({})                                                   # its file is cleaned up ...
        self.assertTrue(legacy.exists())                                    # ... the legacy name stays readable
        self.assertEqual(list(d.parent.glob("*.tmp")), [])

    def test_retention_16_files_and_references(self):
        ctx = {}
        refs = []
        for _ in range(20):
            self.new_frame()
            r = self.shot(ctx)
            refs.append(r)
        files = sorted(self.dir.glob("shot-*.png"))
        self.assertEqual(len(files), live_cli.KEEP_SHOTS)
        self.assertFalse(Path(refs[0]["path"]).exists())                   # the oldest file is gone
        st = live_cli.run(self.dev, ["ref", str(refs[0]["frame"])], ctx)
        self.assertFalse(st["valid"])                                       # and so is its reference
        st = live_cli.run(self.dev, ["ref", str(refs[4]["frame"])], ctx)
        self.assertEqual((st["valid"], st["path_valid"], st["seq"]), (True, True, refs[4]["seq"]))
        Path(refs[4]["path"]).unlink()                                      # a file removed by someone else
        st = live_cli.run(self.dev, ["ref", str(refs[4]["frame"])], ctx)
        self.assertEqual((st["valid"], st["path_valid"]), (True, False))   # the reference outlives its file
        self.assertIn("removed", st["path_reason"])
        # references: the newest KEEP_REFS
        for _ in range(live_cli.KEEP_REFS):
            self.new_frame()
            self.shot(ctx)
        out = live_cli.run(self.dev, ["tap", "10", "10", "--frame", str(refs[0]["frame"])], ctx)
        self.assertIn("is not known here", out["error"])
        self.assertEqual(out["outcome"], "not_sent")
        self.assertEqual(self.hid.sent, [])

    def test_same_tick_files_go_oldest_first(self):
        """Regression (full check, 2026-12-18): files written in the same file-time tick tied and were then ordered
        by their random part, so a newer shot could be removed before an older one. All get one mtime here."""
        ctx = {}
        made = []
        for _ in range(live_cli.KEEP_SHOTS + 4):
            self.new_frame()
            made.append(Path(self.shot(ctx)["path"]))
        t = time.time()
        for f in self.dir.glob("shot-*.png"):
            os.utime(f, (t, t))
        live_cli.cleanup_shots(keep=live_cli.KEEP_SHOTS - 2)
        self.assertEqual([f.exists() for f in made], [False] * 6 + [True] * (live_cli.KEEP_SHOTS - 2))

    def test_files_older_than_15_minutes_are_removed(self):
        self.new_frame()
        ctx = {}
        r = self.shot(ctx)
        old = time.time() - live_cli.SHOT_MAX_AGE - 5
        os.utime(r["path"], (old, old))
        st = live_cli.run(self.dev, ["ref", str(r["frame"])], ctx)          # reading an old ref cleans up
        self.assertFalse(Path(r["path"]).exists())
        self.assertFalse(st["path_valid"])
        other = self.dir / "notes.png"                                      # not ours: left alone
        other.write_bytes(b"x")
        os.utime(other, (old, old))
        live_cli.cleanup_shots()
        self.assertTrue(other.exists())

    def test_restarted_service_refuses_old_numbers_even_with_the_same_seq(self):
        f = self.new_frame()
        ctx1 = {}
        r1 = self.shot(ctx1)
        # "restart": a new context, a new stream counting from 1 again, the same picture and the same seq
        st2 = FakeStream()
        st2.port = self.st.port
        dev2 = Device(st2, read_only=False, own_stream=False, hid=self.hid)
        try:
            f2 = st2.publish(frame_of(picture(1, 160)))
            self.assertEqual(f2.seq, f.seq)
            ctx2 = {}
            r2 = live_cli.run(dev2, ["shot", "--no-grid"], ctx2)
            self.assertNotEqual(r1["frame"], r2["frame"])
            self.assertEqual(r1["seq"], r2["seq"])
            out = live_cli.run(dev2, ["tap", "10", "10", "--frame", str(r1["frame"])], ctx2)
            self.assertIn("is not known here", out["error"])
            self.assertEqual(self.hid.sent, [])
            for bad in ("0", "-3", "99999999999999999999", "abc"):
                out = live_cli.run(dev2, ["tap", "10", "10", "--frame", bad], ctx2)
                self.assertIn("error", out)
            self.assertEqual(self.hid.sent, [])
        finally:
            dev2.close()

    def test_references_are_random_and_bounded(self):
        ctx = {}
        self.new_frame()
        ns = {self.shot(ctx)["frame"] for _ in range(40)}
        self.assertEqual(len(ns), 40)
        self.assertTrue(all(0 < n < 2 ** 53 for n in ns))
        self.assertGreater(max(ns), 10 ** 6)                                # not a counter

    def test_reference_keeps_only_the_luma_plane(self):
        f = self.new_frame()
        ctx = {}
        r = self.shot(ctx)
        ref = ctx["refs"][r["frame"]]["frame"]
        self.assertTrue(ref.is_reference)
        self.assertIsNone(ref._av)
        self.assertLess(ref._y.nbytes, f.size[0] * f.size[1] + 1)
        self.assertEqual(ref.luma(BOX).shape, f.luma(BOX).shape)
        self.assertTrue((ref.luma(BOX) == f.luma(BOX)).all())
        with self.assertRaises(ValueError):
            ref.crop(BOX)                                                  # no picture is kept
        r2 = self.shot(ctx)                                                 # same frame: the plane is shared
        self.assertIs(ctx["refs"][r2["frame"]]["frame"]._y, ref._y)

    def test_tap_with_a_reference_is_checked_against_that_frame(self):
        self.new_frame()
        ctx = {}
        r = self.shot(ctx)
        out = live_cli.run(self.dev, ["tap", "10", "10", "--frame", str(r["frame"])], ctx)
        self.assertEqual((out["checked_against"], out["checked_seq"]), (r["frame"], r["seq"]))
        self.assertEqual(len(self.hid.touches()), 1)
        g = picture(1, 60)
        g[:, :] = 255 - g                                                   # the screen changed under the point
        self.st.publish(frame_of(g))
        out = live_cli.run(self.dev, ["tap", "10", "10", "--frame", str(r["frame"])], ctx)
        self.assertEqual(out.get("outcome"), "not_sent", out)
        self.assertEqual(len(self.hid.touches()), 1)


if __name__ == "__main__":
    unittest.main()
