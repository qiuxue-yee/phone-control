"""Synthetic read-only stream checks. No real port, account or device."""
import unittest
from unittest.mock import Mock, patch
import numpy as np
import av
from phone_control.frame import Frame
from phone_control.stream import Stream


class ReaderTests(unittest.TestCase):
    def test_full_crop_is_exact(self):
        rng = np.random.default_rng(4)
        raw = rng.integers(0, 256, (900, 816), np.uint8)
        for fmt in ("nv12", "yuv420p", "yuvj420p"):
            avframe = av.VideoFrame.from_ndarray(raw, format=fmt)
            for flag in (1, 2):
                avframe.color_range = flag
                for angle in (0, 90, 180, 270):
                    frame = Frame(1, 0, 0, 0, False, angle, (800, 594), _av=avframe)
                    box = (0, 0, *frame.size)
                    with patch("phone_control.frame._color_tables", return_value=None):
                        expected = frame.crop(box)
                    self.assertEqual(frame.crop(box), expected)
                    self.assertEqual(frame.crop((3, 1, 213, 128)), expected.crop((3, 1, 213, 128)))

    def test_rebind_requires_verified_transport(self):
        server = Mock(wireless=True, claim=None)
        stream = Stream("test", server=server)
        stream._fetch_config = Mock()
        stream._open_stream = Mock()
        stream._read_stream = Mock(side_effect=ConnectionError)
        def refuse(**kw):
            stream._stop.set()
            raise RuntimeError("wrong identity")
        server.ensure.side_effect = refuse
        with patch("phone_control.stream.port_open", return_value=True):
            stream._run()
        server.ensure.assert_called_once()
        stream._open_stream.assert_not_called()
        stream._read_stream.assert_called_once()
        self.assertIn("epoch", stream.state())
