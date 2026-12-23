"""Watch one area of the screen and hand the caller a crop each time it changes: `Device.watch_region()`.

    from phone_control import Device, RegionSample

    def process(sample: RegionSample):
        print(sample.seq, sample.image.size)

    with Device.connect(read_only=True) as ipad:
        with ipad.watch_region((100, 100, 400, 300)) as changes:
            for sample in changes:
                process(sample)

Delivery rules (the stream thread decodes and publishes the newest frame and never runs caller code):

* one observer thread per subscription compares the area's luma thumbnail of each new frame with a baseline
  (`min_share` of the cells differ by more than `threshold` grey levels, as `wait_change`). The baseline is the
  first valid frame (no event for it) and then each frame accepted as a change; small changes add up.
* a detected change becomes the one pending item (frame reference + box only: nothing is converted yet). If the
  caller is still busy with the previous sample, a newer change replaces the pending one (`replaced`); the caller
  never works through a backlog. The crop is made from that very frame when the caller takes it, outside every
  lock, after checking the stream is still on the same epoch (connection / session); metadata and pixels come
  from the same frame. The image belongs to the caller (a copy, never a view of a decoder buffer).
* only fresh frames of the current connection count. A new epoch (reconnect, session reset) or a new geometry
  (size / rotation) drops the baseline and the pending item; the box is checked against the new picture first
  (outside it: the iterator raises RegionError) and the next valid frame becomes the new baseline (no event).
* frames the observer never saw (it was slower than the stream) are counted by seq gaps (`skipped_upstream`),
  restarted at each epoch.
* close() (any thread, any number of times) stops the observer, drops the pending item and ends the iteration
  normally; leaving the `with` block does the same and joins the observer. Closing a subscription leaves the
  Device open; closing the Device closes its subscriptions first. A sample already handed out stays valid. Caller
  code is never killed: a handler that is running finishes, and nothing more is delivered after close().
* an observer error (or the box leaving the picture) is raised from the iterator. `timeout` (optional): raise
  FrameTimeout (with `.state`) when a call waited that long without a change (every call waits anew; the
  subscription stays open).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

from .frame import Box, Frame, diff_score
from .stream import FrameTimeout


class RegionError(ValueError):
    """The watched box is not (or no longer) inside the visible picture."""


@dataclass(frozen=True)
class RegionSample:
    """One change of the watched area. `image`: RGB PIL image of `box`, owned by the caller (not a view of the
    frame or a decoder buffer). `seq` / `epoch`: the frame it was cut from. `t_recv`: time.monotonic() when that
    frame was received. `size`: the visible screen size (w, h) of that frame; `rotation`: its rotation."""
    image: object
    box: Box
    seq: int
    epoch: int
    t_recv: float
    size: tuple
    rotation: int


def check_region(box, size: tuple) -> Box:
    try:
        l, t, r, b = (int(v) for v in box)
    except (TypeError, ValueError):
        raise RegionError(f"box {box!r} is not (left, top, right, bottom)") from None
    W, H = size
    if not (0 <= l < r <= W and 0 <= t < b <= H):
        raise RegionError(f"box {(l, t, r, b)} is outside the visible picture {W}x{H} (right / bottom excluded)")
    return l, t, r, b


class RegionWatch:
    """Iterator of RegionSample; see the module notes. Made by Device.watch_region()."""

    def __init__(self, stream, box: Box, min_share: float = 0.002, threshold: int = 18,
                 timeout: Optional[float] = None, block: int = 8, on_close=None):
        self._stream = stream
        f = stream.latest()
        if f is not None:
            box = check_region(box, f.size)            # a clear error now, not later in the observer
        self.box: Box = tuple(int(v) for v in box)
        self.min_share, self.threshold, self.block, self.timeout = min_share, threshold, block, timeout
        self._cond = threading.Condition()
        self._pending: Optional[Frame] = None
        self._closed = False
        self._error: Optional[BaseException] = None
        self._observed_seq = 0
        self._n = {"delivered": 0, "replaced": 0, "skipped_upstream": 0, "observed": 0, "changes": 0,
                   "rebaselines": 0, "dropped_stale": 0}
        self._epoch: Optional[int] = None
        self._geo: Optional[tuple] = None
        self._on_close = on_close
        self._last_delivery = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="phone-watch-region", daemon=True)
        self._thread.start()

    # ---- the observer ----------------------------------------------------------------------------------------
    def _run(self):
        st = self._stream
        base = None
        last = None                                  # seq of the last frame seen in this epoch
        after = 0
        try:
            while not self._closed:
                try:
                    f = st.wait_frame(after, timeout=0.25)
                except FrameTimeout:
                    if st.closed:
                        break
                    continue
                after = f.seq
                if f.epoch != self._epoch:              # reconnect / session reset: start over on this epoch
                    with self._cond:
                        self._epoch, self._geo, base, last = f.epoch, None, None, None
                        if self._pending is not None:
                            self._pending = None
                            self._n["dropped_stale"] += 1
                if last is not None:
                    self._n["skipped_upstream"] += max(0, f.seq - last - 1)
                last = f.seq
                if f.fresh and f.source == "stream":
                    geo = (f.size, f.rotation)
                    if geo != self._geo:
                        check_region(self.box, f.size)   # RegionError -> raised to the caller
                        with self._cond:
                            if self._pending is not None:
                                self._pending = None
                                self._n["dropped_stale"] += 1
                            self._geo, base = geo, None
                            self._n["rebaselines"] += 1
                    lum = f.luma(self.box, self.block)
                    if base is None:
                        base = lum                       # the first valid frame: baseline, no event
                    elif diff_score(base, lum, self.threshold) >= self.min_share:
                        base = lum
                        with self._cond:
                            self._n["changes"] += 1
                            if self._pending is not None:
                                self._n["replaced"] += 1
                            self._pending = f
                            self._cond.notify_all()
                with self._cond:
                    self._observed_seq = f.seq
                    self._n["observed"] += 1
                    self._cond.notify_all()
        except BaseException as e:  # noqa: BLE001  (passed to the caller by the iterator)
            with self._cond:
                self._error = e
                self._pending = None
                self._cond.notify_all()

    # ---- the caller's side -----------------------------------------------------------------------------------
    def __iter__(self):
        return self

    def __next__(self) -> RegionSample:
        deadline = None if self.timeout is None else time.monotonic() + self.timeout   # per call
        while True:
            with self._cond:
                while True:
                    if self._error is not None:
                        err, self._error = self._error, None
                        self._closed = True
                        raise err
                    if self._closed:
                        raise StopIteration
                    if self._pending is not None:
                        f, self._pending = self._pending, None
                        break
                    if deadline is not None:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            raise FrameTimeout(self._stream.state())
                        self._cond.wait(min(left, 0.5))
                    else:
                        self._cond.wait(0.5)
            # outside the lock: check the frame still belongs to the current epoch, then cut the crop from it
            if f.epoch != self._stream.epoch:
                with self._cond:
                    self._n["dropped_stale"] += 1
                continue
            img = f.crop(self.box)
            with self._cond:
                if self._closed:
                    raise StopIteration
                self._n["delivered"] += 1
                self._last_delivery = time.monotonic()
            return RegionSample(image=img, box=self.box, seq=f.seq, epoch=f.epoch, t_recv=f.t_recv, size=f.size,
                                rotation=f.rotation)

    def stats(self) -> dict:
        """delivered (samples handed out), replaced (pending items overwritten before being taken),
        skipped_upstream (frames the observer never saw), observed, changes, rebaselines, dropped_stale."""
        with self._cond:
            return dict(self._n, pending=self._pending is not None, closed=self._closed, epoch=self._epoch)

    def _wait_observed(self, seq: int, timeout: float = 5.0) -> bool:
        """Test helper: wait until the observer has finished with frame SEQ (or a later one)."""
        with self._cond:
            return self._cond.wait_for(lambda: self._observed_seq >= seq or self._closed, timeout)

    def _wait_pending(self, seq: int, timeout: float = 5.0) -> bool:
        """Test helper: wait until frame SEQ is the pending item."""
        with self._cond:
            return self._cond.wait_for(lambda: (self._pending is not None and self._pending.seq == seq)
                                       or self._closed, timeout)

    def close(self):
        with self._cond:
            already = self._closed
            self._closed = True
            self._pending = None
            self._cond.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(2.0)
        if not already and self._on_close is not None:
            self._on_close(self)

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> "RegionWatch":
        return self

    def __exit__(self, *exc):
        self.close()
