"""The one "wait until the screen is still" for everything that acts and then reads: phone_control.Device, the
phone service (Phone.wait_still: before OCR, after taps, before typing) and the agent's observation step.

Still = no visible change in AREA for QUIET seconds, judged on the frames themselves (8x8-block luma, the same
change measure as phone_control.frame.diff_score that study's scroll filter uses). No frames is not a still
screen: a stalled or reconnecting stream is waited out until TIMEOUT.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from .frame import Box, Frame, diff_score
from .stream import FrameTimeout
from .watch import RegionError


def _latest(stream) -> Frame:
    f = stream.latest()
    if f is None:
        raise FrameTimeout(stream.state())
    return f


def wait_still(stream, area: Optional[Box] = None, quiet: float = 0.3, timeout: float = 3.0,
               min_share: float = 0.002, since: float = 0.0, check: Optional[Callable[[], None]] = None) -> Frame:
    """Wait until AREA of STREAM (a phone_control.stream.Stream) stops changing and return the newest frame.
    SINCE (time.monotonic()): count the screen as moving at least until then (an action was just sent and its
    first changed frame may not have arrived yet). CHECK is called while waiting (raise from it to cancel).
    Raises FrameTimeout if still moving (or no frames) after TIMEOUT; RegionError if AREA falls outside the
    picture after a turn."""
    deadline = time.monotonic() + timeout
    ref = _latest(stream)
    if area is not None:
        ref.check_box(area)
    ref_l = ref.luma(area)
    last_move = time.monotonic() if time.monotonic() - ref.t_recv < quiet else ref.t_recv
    last_move = max(last_move, since)
    while True:
        now = time.monotonic()
        if now - last_move >= quiet:
            st = stream.state()
            if st["state"] == "closed":
                raise FrameTimeout(st)
            if st["state"] not in ("stalled", "reconnecting", "starting"):
                return _latest(stream)
            # no frames because the device went silent (serve-web flags this for a moment around each session
            # restart, e.g. when another reader joins) or the stream reconnects: not a still screen. Keep
            # waiting (quiet counts again from the end of the silence); only a silence that lasts until
            # TIMEOUT is an error.
            last_move = now
        if now >= deadline:
            raise FrameTimeout(stream.state())
        if check is not None:
            check()
        try:
            f = stream.wait_frame(ref.seq, timeout=min(deadline - now, quiet - (now - last_move), 0.1) + 0.01)
        except FrameTimeout:
            if stream.closed:
                raise
            continue
        if f.size != ref.size or f.rotation != ref.rotation or f.epoch != ref.epoch:
            if area is not None:
                try:
                    f.check_box(area)
                except ValueError:
                    raise RegionError(f"area {area} is outside the picture after it turned "
                                      f"({ref.size} -> {f.size})") from None
            last_move, ref_l, ref = f.t_recv, f.luma(area), f
            continue
        l = f.luma(area)
        if diff_score(ref_l, l) >= min_share:
            last_move = f.t_recv
            ref_l = l
        ref = f

