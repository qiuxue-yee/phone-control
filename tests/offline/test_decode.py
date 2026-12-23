"""The decoders (phase 5, E): the GPU decoders (when this PC has them) give the same pictures as the software
decoder, through every Frame path (crop, image, luma); a GPU decoder that fails falls back to software."""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import av  # noqa: E402

from phone_control import stream as st_mod  # noqa: E402
from phone_control.frame import Frame  # noqa: E402
from test_live import aus  # noqa: E402


PW, PH = 640, 480                     # native picture (GPU decoders refuse very small pictures)
_PACKETS = None


def packets():
    """Three textured pictures (full range, as the device sends), libx265, every one a keyframe: Annex B packets."""
    global _PACKETS
    if _PACKETS is None:
        import fractions
        enc = av.CodecContext.create("libx265", "w")
        enc.width, enc.height, enc.pix_fmt = PW, PH, "yuvj420p"
        enc.time_base = fractions.Fraction(1, 30)
        enc.options = {"x265-params": "keyint=1:log-level=none:repeat-headers=1", "preset": "ultrafast"}
        rng = np.random.default_rng(5)
        out = []
        for i in range(3):
            rgb = np.zeros((PH, PW, 3), np.uint8)
            for _ in range(40):
                x, y = rng.integers(0, PW - 60), rng.integers(0, PH - 40)
                rgb[y:y + 40, x:x + 60] = rng.integers(0, 255, 3)
            fr = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuvj420p")
            fr.pts = i
            out += [bytes(p) for p in enc.encode(fr)]
        out += [bytes(p) for p in enc.encode(None)]
        _PACKETS = out
    return _PACKETS


def decode_all(kind):
    """Decode the test pictures with one decoder kind ('sw', 'cuda', 'd3d11va'); None if unavailable."""
    if kind == "sw":
        c = av.CodecContext.create("hevc", "r")
    else:
        try:
            from av.codec.hwaccel import HWAccel
            c = av.CodecContext.create("hevc", "r", hwaccel=HWAccel(device_type=kind, allow_software_fallback=False))
        except Exception:  # noqa: BLE001
            return None
    out = []
    try:
        for pkt in packets():
            out += c.decode(av.Packet(pkt))
        out += c.decode(None)
    except Exception:  # noqa: BLE001
        return None
    return out


def frame(fr):
    return Frame(seq=1, t_recv=0.0, t_decoded=0.0, wall=0.0, key=True, rotation=90, display=(PW, PH), _av=fr)


class Decoders(unittest.TestCase):
    def test_gpu_pictures_match_software(self):
        sw = decode_all("sw")
        self.assertTrue(sw)
        tried = []
        for kind in ("cuda", "d3d11va"):
            hw = decode_all(kind)
            if not hw:
                continue
            tried.append(kind)
            self.assertEqual(len(hw), len(sw))
            for a, b in zip(sw, hw):
                self.assertEqual((a.format.name, b.format.name, b.color_range), ("yuvj420p", "nv12", 2))
                fa, fb = frame(a), frame(b)
                box = (10, 10, min(200, fa.size[0]), min(120, fa.size[1]))
                for ia, ib in ((fa.crop(box), fb.crop(box)), (fa.image(), fb.image())):
                    d = np.abs(np.asarray(ia, np.int16) - np.asarray(ib, np.int16))
                    self.assertLess(float(d.mean()), 2.0, kind)
                la, lb = fa.luma(box), fb.luma(box)
                self.assertLess(float(np.abs(la - lb).mean()), 1.5, kind)
                self.assertTrue((frame(b).reference().luma(box) == lb).all())
        if not tried:
            self.skipTest("no GPU decoder on this PC")

    def test_failing_gpu_decoder_falls_back_to_software(self):
        s = st_mod.Stream.__new__(st_mod.Stream)
        s._hw_failed, s.decoder = {}, None
        s.n = __import__("collections").Counter()
        s._decode_ms = __import__("collections").deque(maxlen=10)
        published = []
        s._publish = lambda fr, key, t, td: published.append(fr)
        old = st_mod.DECODE
        try:
            st_mod.DECODE = "cuda"
            c = s._new_codec()

            self.assertEqual(s.decoder, "cuda") if c is not None and "cuda" not in s._hw_failed else None

            class Broken:
                def decode(self, pkt):
                    raise av.error.InvalidDataError(1, "broken")
            s.decoder = "cuda"                                         # as if the GPU decoder were in use
            c2 = s._decode(Broken(), aus()[0], True, 0.0)            # fails on a keyframe ...
            self.assertIn("cuda", s._hw_failed)
            self.assertEqual(s.decoder, "sw")
            self.assertEqual(len(published), 1)                       # ... which software decodes at once
            self.assertEqual(published[0].format.name, "yuv420p")
            s._decode(c2, aus()[1], True, 0.0)
            self.assertEqual(len(published), 2)
        finally:
            st_mod.DECODE = old

    def test_sw_forced(self):
        s = st_mod.Stream.__new__(st_mod.Stream)
        s._hw_failed, s.decoder = {}, None
        old = st_mod.DECODE
        try:
            st_mod.DECODE = "sw"
            s._new_codec()
            self.assertEqual(s.decoder, "sw")
        finally:
            st_mod.DECODE = old


if __name__ == "__main__":
    unittest.main()
