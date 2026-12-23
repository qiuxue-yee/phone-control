"""Device: live frames and (optionally) control of one USB iPad / iPhone, from any Python program.

    from phone_control import Device
    with Device.connect(read_only=True) as ipad:
        f = ipad.latest()                     # newest frame in memory
        part = f.crop((100, 100, 400, 300))   # PIL image, visible pixels

Reading never touches the device: no taps, no wake-up, no model, nothing written to disk. Control needs
`read_only=False`; every gesture is sent once (never replayed when its outcome is unknown), one at a time per
Device and one at a time per device across processes (a cross-process input lock, from the first touch down to
the last lift; readers never take it), and can be cancelled from another thread. `watch_region(box)` hands the
caller a crop each time an area changes (see phone_control.watch).

Side effects to know: the shared stream process keeps the screen from auto-locking while it runs (it holds a
power assertion; it does not wake a locked or sleeping device). `type_text` (non-ASCII, or by default) puts the
text on the device clipboard and pastes it.
"""
from __future__ import annotations

import http.client
import json
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import Iterator, Optional

from ._server import StreamError, stream_port
from ._xlock import FileLock, LockTimeout, state_dir
from .frame import Box, Frame, diff_score
from .hid import ControlError, HttpHID, IndigoHID
from .still import wait_still
from .stream import FrameTimeout, Stream
from .watch import RegionError, RegionSample, RegionWatch


class ReadOnlyError(PermissionError):
    pass


class StaleFrame(RuntimeError):
    """The coordinates came from a frame that no longer matches the screen (turned, or changed under the point)."""


class Cancelled(RuntimeError):
    """The work was cancelled. `sent` is False when nothing reached the device (cancelled before the commit point),
    True when the gesture had started (a held finger was lifted at once)."""

    def __init__(self, msg: str = "cancelled", sent: bool = False):
        super().__init__(msg)
        self.sent = sent


def input_lock(port: int) -> FileLock:
    """The cross-process input lock of the device served on PORT (one gesture at a time across processes)."""
    return FileLock(state_dir() / f"input-{port}.lock")


@dataclass
class Action:
    """What was sent. `before` is the newest frame at sending time; frames received after `t_sent` can show the
    result (`wait_change(since=action)`)."""
    kind: str
    t_sent: float
    submit_ms: float               # until the device's input queue accepted the first event (finger down / key)
    gesture_ms: float              # the whole gesture as sent (holds and moves included)
    via: str = ""                  # input path: indigo (own CoreDevice HID) or serve-web
    before: Optional[Frame] = None
    after: Optional[Frame] = None
    result_ms: Optional[float] = None
    info: dict = field(default_factory=dict)


_KEY_NAMES = None


def _key_usages(combo: str) -> list[int]:
    global _KEY_NAMES
    from pymobiledevice3.remote.core_device import hid_service as h
    if _KEY_NAMES is None:
        _KEY_NAMES = {"cmd": h.KEY_LEFT_GUI, "shift": h.KEY_LEFT_SHIFT, "ctrl": h.KEY_LEFT_CTRL,
                      "alt": h.KEY_LEFT_ALT, "option": h.KEY_LEFT_ALT, "enter": h.KEY_ENTER, "return": h.KEY_ENTER,
                      "esc": h.KEY_ESC, "space": h.KEY_SPACE, "tab": h.KEY_TAB, "backspace": h.KEY_BACKSPACE,
                      "delete": h.KEY_BACKSPACE, "up": h.KEY_UP, "down": h.KEY_DOWN, "left": h.KEY_LEFT,
                      "right": h.KEY_RIGHT}
    out = []
    for part in combo.lower().split("+"):
        if part in _KEY_NAMES:
            out.append(_KEY_NAMES[part])
        elif len(part) == 1 and part in h.ASCII_TO_HID:
            out.append(h.ASCII_TO_HID[part][0])
        else:
            raise ValueError(f"unknown key {part!r}")
    return out


class Device:
    def __init__(self, stream: Stream, read_only: bool, own_stream: bool = True, hid=None, hid_opener=None):
        self._stream = stream
        self._own_stream = own_stream            # False: a stream shared with its owner (the phone service)
        self.read_only = read_only
        self._act = threading.Lock()
        self._state = threading.Lock()           # short: cancel() vs the commit point of a gesture
        self._gen = 0                            # +1 per cancel(): work begun (or queued) before it is dropped
        self._g = 0                              # the generation of the gesture being sent
        self._watches: "weakref.WeakSet[RegionWatch]" = weakref.WeakSet()
        self.input_recoveries = 0
        self._tokens: "weakref.WeakSet[threading.Event]" = weakref.WeakSet()
        self.port = stream.port
        self._web = HttpHID(stream.port)         # keys, paste, rotate; touches when Indigo is unavailable
        self._hid = hid                          # IndigoHID once open (None: not yet / not available)
        self._own_hid = hid is None
        self._opener: Optional[threading.Thread] = hid_opener
        self.hid_error: Optional[str] = None
        if not read_only:
            stream.on_reset.append(self.warm_up)     # a session restart drops serve-web's input service

    # ---- lifecycle ------------------------------------------------------------------------------------------
    @classmethod
    def connect(cls, serial: Optional[str] = None, read_only: bool = True, timeout: float = 30,
                launch: bool = True, port: Optional[int] = None, fresh: bool = True, hid: str = "web",
                _server=None, *, wireless=False, roaming=False) -> "Device":
        """Attach to the running stream (or start one) and wait for the first frame.
        LAUNCH=False: only attach; raises StreamError('not_running') if nothing streams.
        FRESH (default): also wait (up to ~6 s) until the picture is current. A reader that joins a running
        stream first gets its cached keyframe, which may be old (`Frame.fresh` False); on a still screen the
        current one can take ~3 s. FRESH=False returns at once.
        HID (control only): 'web' (default) sends touches through the stream server; 'indigo' also opens this
        process's own CoreDevice input (~1 s, in parallel with the stream; it keeps working across stream
        session restarts); 'auto' uses Indigo once it is open, serve-web until then or if it fails.
        Measured 2026-12-17 (USB iPad, kept-alive connection): both show a tap / move a list equally fast."""
        if hid not in ("auto", "indigo", "web"):
            raise ValueError("hid is 'auto', 'indigo' or 'web'")
        if port is None:                 # each device has its own stream port (logs/run/devices.json)
            port = _server.port if _server is not None else stream_port(serial)
        if wireless or roaming:
            from ._server import Server
            if not read_only or not serial or _server is not None or (wireless and roaming):
                raise ValueError("wireless requires read_only and an explicit serial")
            _server = Server(serial, port, wireless=True, roaming=roaming)
        _require_runtime()
        box: dict = {}
        opener = None
        if not read_only and hid != "web":
            def open_hid():
                try:
                    box["hid"] = IndigoHID.open(serial)
                except BaseException as e:  # noqa: BLE001
                    box["error"] = f"{type(e).__name__}: {e}"[:200]
            opener = threading.Thread(target=open_hid, name="phone-hid-open", daemon=True)
            opener.start()
        warmed = []

        def warm(stream):
            # serve-web opens its input service on the first input request (~0.7 s); keys and paste use it.
            # Ask for it now, while the first frame is on its way: a lone "lift finger" at a corner touches
            # nothing (no finger is down).
            if not read_only:
                warmed.append(time.monotonic())
                h = HttpHID(port)
                h.warm_up()
                h.close()
        try:
            st = Stream(serial, port=port, launch=launch, server=_server).start(timeout=timeout, on_server=warm,
                                                                                fresh=fresh)
        except BaseException:
            if opener is not None:
                opener.join(20)
                if "hid" in box:
                    box["hid"].close()
            raise
        dev = cls(st, read_only, hid_opener=opener)
        dev._open_box = box
        if hid == "indigo":
            if dev._indigo(wait=20) is None:
                dev.close()
                raise ControlError(f"Indigo input not available: {dev.hid_error}")
        if warmed and st.how == "launched":
            time.sleep(max(0.0, warmed[0] + 0.9 - time.monotonic()))
        return dev

    def _indigo(self, wait: float = 5.0) -> Optional[IndigoHID]:
        """The Indigo transport, waiting up to WAIT s for it to finish opening; None if it is not available."""
        if self._hid is None and self._opener is not None:
            self._opener.join(wait)
            if self._opener.is_alive():
                return None                          # still opening: this gesture goes over serve-web
            box = getattr(self, "_open_box", {})
            self._hid, self.hid_error = box.get("hid"), box.get("error")
            self._opener = None
        return self._hid

    @property
    def via(self) -> str:
        """The touch input path in use: 'indigo' or 'serve-web'."""
        return (self._indigo(wait=0) or self._web).name

    def warm_up(self):
        """Ask serve-web to open its input service now (it does so on the first input, ~0.7 s): a lone 'lift
        finger' at a corner, which touches nothing because no finger is down."""
        if not self.read_only:
            with self._act:
                self._web.warm_up()

    def close(self) -> str:
        """Release what this Device holds: its region subscriptions first, then its input, then (if it is the
        last reader and this project started it) the stream process. Other programs keep reading."""
        for w in list(self._watches):
            w.close()
        self.cancel()
        if self.warm_up in self._stream.on_reset:
            self._stream.on_reset.remove(self.warm_up)
        self._web.close()
        if self._own_hid:
            h = self._indigo(wait=20) if self._opener is not None else self._hid
            if h is not None:
                h.close()
            self._hid = None
        return self._stream.close() if self._own_stream else "kept (shared stream)"

    def __enter__(self) -> "Device":
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def owns_stream(self) -> bool:
        return self._stream.server.owned

    # ---- reading --------------------------------------------------------------------------------------------
    def latest(self) -> Frame:
        """The newest frame (in memory, no waiting). It may be old if the screen is still: see `state()`."""
        f = self._stream.latest()
        if f is None:
            raise FrameTimeout(self._stream.state())
        return f

    def wait_frame(self, after: Optional[Frame | int] = None, timeout: Optional[float] = 5.0) -> Frame:
        """The next frame newer than AFTER (a Frame or seq; default: the newest now). Raises FrameTimeout."""
        seq = after.seq if isinstance(after, Frame) else (after if after is not None else self._stream.seq)
        return self._stream.wait_frame(seq, timeout)

    def frames(self, timeout: Optional[float] = None, fresh: bool = False) -> Iterator[Frame]:
        """Yield frames as they arrive. The first is the current newest frame (FRESH: wait for a newer one);
        then each next newer frame, skipping any that came while the caller was busy (see `Frame.seq`).
        TIMEOUT: longest wait for one new frame (None: wait forever; a still screen sends nothing but a
        keyframe every ~10 s). Raises FrameTimeout, whose `.state` says still / stalled / reconnecting."""
        f = None if fresh else self._stream.latest()
        if f is None:
            f = self.wait_frame(timeout=timeout)
        while True:
            yield f
            f = self._stream.wait_frame(f.seq, timeout)

    def changed(self, area: Optional[Box], a: Frame, b: Optional[Frame] = None, threshold: int = 18) -> float:
        """Share (0..1) of AREA that differs between frames A and B (default: newest). 0 = same picture."""
        b = b or self.latest()
        if a.size != b.size:
            return 1.0
        return diff_score(a.luma(area), b.luma(area), threshold)

    def wait_change(self, area: Optional[Box] = None, since: Optional[Frame | Action] = None,
                    timeout: float = 5.0, min_share: float = 0.002) -> Frame:
        """The first frame (received after SINCE) whose AREA differs from SINCE's picture. SINCE: a Frame, or an
        Action (then only frames that arrived after it was sent count; its `before` frame is the baseline).
        Raises FrameTimeout when nothing changed in time; its `.state` tells still from stalled."""
        t_min = 0.0
        if isinstance(since, Action):
            t_min, base = since.t_sent, since.before or self.latest()
        else:
            base = since or self.latest()
        return self._watch(area, base, t_min, timeout, min_share, gen=self._gen)

    def _watch(self, area, base: Frame, t_min: float, timeout: float, min_share: float = 0.002,
               stop: Optional[threading.Event] = None, gen: Optional[int] = None) -> Frame:
        gen = self._gen if gen is None else gen
        ref = base.luma(area)
        deadline = time.monotonic() + timeout
        seq = base.seq
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or (stop is not None and stop.is_set()):
                raise FrameTimeout(self._stream.state())
            self._check_cancel(gen)
            try:
                f = self._stream.wait_frame(seq, timeout=min(left, 0.1))
            except FrameTimeout:
                if self._stream.closed:
                    raise
                continue
            seq = f.seq
            if f.t_recv <= t_min:
                continue
            if f.size != base.size:
                return f                              # turned: certainly changed
            if diff_score(ref, f.luma(area)) >= min_share:
                return f

    def watch_region(self, box: Box, min_share: float = 0.002, threshold: int = 18,
                     timeout: Optional[float] = None) -> RegionWatch:
        """Subscribe to changes of BOX (visible pixels, (left, top, right, bottom), right / bottom excluded):
        iterate the returned object (a context manager) for RegionSample items, one per change, each cut from the
        very frame where the change was seen. A slow caller gets the newest change next, never a backlog. Raises
        RegionError at once if BOX is outside the picture. See phone_control.watch for the full rules."""
        w = RegionWatch(self._stream, box, min_share=min_share, threshold=threshold, timeout=timeout,
                        on_close=self._watches.discard)
        self._watches.add(w)
        return w

    def wait_still(self, area: Optional[Box] = None, quiet: float = 0.3, timeout: float = 3.0,
                   min_share: float = 0.002) -> Frame:
        """Wait until AREA stops changing (no visible change for QUIET s: animations, scrolling and fading
        indicators done) and return the newest frame. Use it instead of fixed sleeps between actions.
        Raises FrameTimeout if it is still moving after TIMEOUT s, and also when frames stay stopped until then
        because the device went silent or the stream is reconnecting (no frames is not the same as a still screen;
        a short silence, as around a stream session restart, is waited out). A turn
        (new size or rotation) counts as movement; AREA is checked against the new picture before it is read
        (outside it: RegionError)."""
        gen = self._gen
        return wait_still(self._stream, area, quiet, timeout, min_share, check=lambda: self._check_cancel(gen))

    def state(self) -> dict:
        """live (frames arriving) / still (connected, screen not moving) / stalled (device silent) /
        reconnecting / unknown (no reliable signal) / closed."""
        return self._stream.state()

    def stats(self) -> dict:
        return self._stream.stats()

    def snapshot(self, timeout: float = 30) -> Frame:
        """Single screenshot over the device's capture service (slow, ~1-3 s): the fallback when the stream
        cannot run. The frame says source='screenshot'."""
        return _snapshot(self._stream.server.serial, timeout)

    # ---- control --------------------------------------------------------------------------------------------
    def cancel(self):
        """Stop, from any thread: the gesture being sent ends at once (a held finger is lifted), gestures still
        queued behind it (or waiting for the input lock) are dropped unsent, waits (wait_change / wait_still /
        observe) raise Cancelled, and every `cancel_event()` handed out so far is set (e.g. a pending
        vision.locate drops its late answer). Only work this Device instance had accepted is affected; reading
        frames is not, and anything started after cancel() runs normally. Never blocks behind a gesture.
        Ordering with a gesture's commit point is strict: cancel first = nothing sent; commit first = the gesture
        counts as sent (and is stopped as soon as possible)."""
        with self._state:
            self._gen += 1
        for ev in list(self._tokens):
            ev.set()

    def token(self) -> int:
        """The current cancel generation. Take it when a request is accepted and pass it as `token=` to the
        gesture(s) that request makes: a cancel() in between (queue, OCR, model, checks) drops them unsent,
        even though they are only called afterwards."""
        return self._gen

    def check_token(self, token: Optional[int]):
        """Raise Cancelled (nothing sent) if cancel() was called since TOKEN was taken."""
        if token is not None and self._gen != token:
            raise Cancelled("cancelled; nothing sent", sent=False)

    def cancel_event(self) -> threading.Event:
        """An Event that the next cancel() sets: pass it to vision.locate(cancel=...) / locate_async."""
        ev = threading.Event()
        self._tokens.add(ev)
        return ev

    def _check_cancel(self, gen: Optional[int] = None):
        if self._gen != (self._g if gen is None else gen):
            raise Cancelled("cancelled", sent=gen is None)

    def _ready_to_act(self, wait: float = 8.0):
        if self.read_only:
            raise ReadOnlyError("this Device was opened read_only=True; use Device.connect(read_only=False)")
        st = self._stream.state()
        # serve-web flags the device silent around each stream session restart (a reader joining, a fresh
        # keyframe, and on its own after ~9 s of a static screen: "nothing from the device ... restarting"); input
        # sent then may be dropped. Wait that out (cancellable, up to WAIT s) before refusing.
        deadline = time.monotonic() + wait
        gen = self._gen
        while st["state"] in ("reconnecting", "starting", "stalled") and time.monotonic() < deadline:
            if self._gen != gen:
                break
            time.sleep(0.05)
            st = self._stream.state()
        if st["state"] in ("closed", "reconnecting", "starting", "stalled"):
            e = ControlError(f"device not available ({st['state']}); nothing sent")
            e.sent = False
            raise e

    def _mark(self):
        if self._first is None:
            self._first = time.monotonic()

    def _down(self, p):
        self._t.down(*p); self._mark()

    def _move(self, p):
        self._t.move(*p)

    def _up(self, p):
        self._t.up(*p)

    def _web_post(self, path: str, obj: dict):
        self._web.post(path, obj); self._mark()

    def _point(self, x: float, y: float, frame: Optional[Frame], guard: int) -> tuple[tuple[float, float], Frame]:
        """Check FRAME against the screen right now and map (X, Y) to touch space. Called inside the action lock,
        immediately before sending: a gesture that waited in the queue is checked against the screen as it is
        when its turn comes, not as it was when it was asked for."""
        now = self.latest()
        ref = frame or now
        if frame is not None:
            if frame.source != "stream":
                raise StaleFrame("positions from a screenshot / image frame cannot be tapped; use a stream frame")
            st = self._stream
            if frame.origin != getattr(st, "id", frame.origin):
                raise StaleFrame(f"frame {frame.seq} came from another stream connection; read the position again")
            ep = getattr(st, "epoch", now.epoch)
            if frame.epoch != ep or now.epoch != ep:
                raise StaleFrame(f"the stream reconnected since frame {frame.seq}; read the position again")
            if not now.fresh:
                raise StaleFrame("the current picture is a cached one (just reconnected); wait for a fresh frame")
            if frame.size != now.size or frame.rotation != now.rotation:
                raise StaleFrame(f"the screen turned since frame {frame.seq} ({frame.size} -> {now.size}); "
                                 f"read the position again")
            if guard and frame.seq != now.seq:
                W, H = now.size
                box = (max(0, int(x) - guard), max(0, int(y) - guard), min(W, int(x) + guard), min(H, int(y) + guard))
                share = diff_score(frame.luma(box, block=4), now.luma(box, block=4))
                if share > 0.02:
                    raise StaleFrame(f"the picture under ({x:.0f},{y:.0f}) changed since frame {frame.seq} "
                                     f"({share:.0%} of the area); read the position again")
        if ref.source != "stream":
            raise StaleFrame("positions from a screenshot frame cannot be tapped; use a stream frame")
        W, H = ref.size
        if not (0 <= x < W and 0 <= y < H):
            raise ValueError(f"({x}, {y}) is outside the visible picture {W}x{H}")
        return ref.to_device(x, y), now

    def _recover_input(self, prev: str):
        """The previous holder of the input lock died in the middle of a gesture: lift any finger it left down,
        then look at the screen again (a new frame) before anything else is checked. Its gesture is never
        replayed."""
        self.input_recoveries += 1
        h = HttpHID(self.port)
        try:
            h.up(0.0, 0.0)                           # a lone 'lift' ends any touch still in progress
        except ControlError:
            pass
        finally:
            h.close()
        try:
            self._stream.wait_frame(self._stream.seq, timeout=1.0)
        except FrameTimeout:
            pass
        return {"recovered_from": prev[:60]}

    def _gesture(self, kind: str, fn, observe: Optional[Box | bool], timeout: float, info: dict,
                 touch: bool = True, gen: Optional[int] = None, prep=None) -> Action:
        """Send one gesture. GEN: the cancel generation when it was asked for (a cancel() since then drops it
        unsent). PREP: checks done right before sending, inside the locks (frame still valid?); its return value
        is passed to FN. Order: this Device's lock -> the device's cross-process input lock (waiting for it can be
        cancelled) -> recovery if its last owner died mid-gesture -> PREP -> commit point -> first event."""
        gen = self._gen if gen is None else gen
        self._ready_to_act()
        if self._gen != gen:
            raise Cancelled("cancelled before sending; nothing sent")
        with self._act:
            if self._gen != gen:
                raise Cancelled("cancelled before sending; nothing sent")
            lock = input_lock(self.port)
            try:
                lock.acquire(timeout=30, cancelled=lambda: self._gen != gen)
            except LockTimeout:
                if self._gen != gen:
                    raise Cancelled("cancelled while waiting for the input; nothing sent") from None
                raise ControlError("another program has held the device input for 30 s; nothing sent") from None
            try:
                if lock.previous_state.startswith("busy"):
                    info["input"] = self._recover_input(lock.previous_state)
                self._ready_to_act()                   # the device may have gone while this waited its turn
                arg = prep() if prep is not None else None
                with self._state:                      # the commit point: cancel before it = nothing sent
                    if self._gen != gen:
                        raise Cancelled("cancelled before sending; nothing sent")
                    self._g = gen
                lock.set_state(f"busy {kind} pid={__import__('os').getpid()}")
                self._t = (self._indigo(wait=0) or self._web) if touch else self._web
                before = self._stream.latest()
                self._first = None
                watcher = None
                t0 = time.monotonic()
                if observe is not None and observe is not False and before is not None:
                    # watch frames while the gesture is still being sent: a list follows a finger long before it lifts
                    watcher = _Watcher(self, None if observe is True else observe, before, t0, gen)
                try:
                    fn(arg) if prep is not None else fn()
                except BaseException as e:
                    if watcher:
                        watcher.stop.set()
                    if isinstance(e, (ControlError, Cancelled)):
                        e.sent = True                  # committed: it may have reached the device
                    raise
                t1 = time.monotonic()
            finally:
                if lock.held:
                    try:
                        lock.set_state("idle")         # finished or stopped here: only a dead process leaves 'busy'
                    except OSError:
                        pass
                lock.release()
            first = self._first or t1
            a = Action(kind, t_sent=t0, submit_ms=round((first - t0) * 1000, 1),
                       gesture_ms=round((t1 - t0) * 1000, 1), via=self._t.name, before=before, info=info)
        if watcher is not None:
            watcher.join(timeout)                      # TIMEOUT counts from the end of the gesture
            if watcher.is_alive():
                watcher.stop.set()
                watcher.join(1)
            if watcher.frame is not None:
                a.after = watcher.frame
                a.result_ms = round((a.after.t_recv - a.t_sent) * 1000, 1)
            else:
                a.info["observe"] = watcher.state or self._stream.state()
        a.info["outcome"] = ("sent_seen" if a.after is not None else
                             "sent_unknown" if watcher is not None else "sent")
        return a

    def tap(self, x: float, y: float, frame: Optional[Frame] = None, hold: float = 0.02, guard: int = 60,
            observe: Optional[Box | bool] = None, timeout: float = 2.0, token: Optional[int] = None) -> Action:
        """Tap visible pixel (X, Y). FRAME: the frame the position was read from; checked right before sending
        (after any queue) and refused (StaleFrame, nothing sent) if the screen turned, the stream reconnected, the
        frame is from another stream, or the picture within GUARD px of the point changed since. OBSERVE: an area (or True =
        whole screen) to wait for a visible change, filling `Action.after` / `result_ms`. HOLD: seconds the finger
        stays down (apps react on lift: 0.02 s shows ~35 ms sooner than the usual 0.05 s). TOKEN: see token()."""
        gen = self._gen if token is None else token

        def go(pn):
            p = pn[0]
            self._down(p)
            try:
                self._sleep(hold)
            finally:                                   # also when cancelled: lift the finger
                self._up(p)
        return self._gesture("tap", go, observe, timeout, {"at": [x, y], "hold": hold}, gen=gen,
                             prep=lambda: self._point(x, y, frame, guard))

    def long_press(self, x: float, y: float, seconds: float = 0.8, frame: Optional[Frame] = None,
                   observe: Optional[Box | bool] = None, timeout: float = 2.0, token: Optional[int] = None) -> Action:
        return self.tap(x, y, frame=frame, hold=max(seconds, 0.1), observe=observe, timeout=timeout, token=token)

    def swipe(self, x1: float, y1: float, x2: float, y2: float, duration: float = 0.3, hold_start: float = 0.0,
              hold_end: float = 0.0, frame: Optional[Frame] = None, observe: Optional[Box | bool] = None,
              timeout: float = 2.0, ease: str = "linear", token: Optional[int] = None) -> Action:
        """Drag from (X1, Y1) to (X2, Y2) in DURATION s. HOLD_START > 0.5 makes it a long-press drag (move an
        icon / item); HOLD_END keeps the finger at the end. EASE='out' slows the finger down to a stop before it
        lifts, so a list stops where the finger stopped (a linear drag leaves it gliding for ~2 s: measured on
        the iPad, holding the finger still at the end does not cancel that)."""
        if ease not in ("linear", "out"):
            raise ValueError("ease is 'linear' or 'out'")
        gen = self._gen if token is None else token
        steps = max(6, int(duration / 0.016))

        def prep():
            a, now = self._point(x1, y1, frame, 0)
            ref = frame or now
            W, H = ref.size
            return a, ref.to_device(min(max(x2, 0), W - 1), min(max(y2, 0), H - 1))

        def go(ab):
            a, b = ab
            last = a
            down = False
            try:
                self._down(a)
                down = True
                self._sleep(hold_start)
                t0 = time.monotonic()
                for i in range(1, steps + 1):
                    k = i / steps
                    m = 1 - (1 - k) ** 3 if ease == "out" else k
                    last = (a[0] + (b[0] - a[0]) * m, a[1] + (b[1] - a[1]) * m)
                    self._sleep_until(t0 + duration * k)
                    self._move(last)
                end = time.monotonic() + hold_end
                while time.monotonic() < end:
                    self._sleep(0.05)
                    self._move(last)
                self._up(last)
                down = False
            finally:
                if down:                               # cancelled or failed mid-gesture: lift the finger
                    try:
                        self._up(last)
                    except ControlError:
                        pass
        return self._gesture("swipe", go, observe, timeout, {"from": [x1, y1], "to": [x2, y2], "secs": duration,
                                                             "ease": ease}, gen=gen, prep=prep)

    def scroll(self, direction: str = "down", amount: float = 0.35, at: Optional[tuple[float, float]] = None,
               observe: Optional[Box | bool] = None, timeout: float = 2.0, token: Optional[int] = None) -> Action:
        """Scroll the content: 'down' shows what is below (the finger moves up). AMOUNT: share of the screen
        height (or width for left/right). AT: where to put the finger (default: centre)."""
        f = self.latest()
        W, H = f.size
        cx, cy = at or (W / 2, H / 2)
        dy = amount * H / 2
        dx = amount * W / 2
        vec = {"down": (0, -dy), "up": (0, dy), "right": (-dx, 0), "left": (dx, 0)}[direction]
        # ease-out: the content stops where the finger stops. Measured 2026-12-17 (Goodnotes list, 8 runs each):
        # still after 770 ms, moved 425 px every time; the old linear drag + 0.25 s hold: 3.2 s, gliding up to 720 px
        return self.swipe(cx - vec[0], cy - vec[1], cx + vec[0], cy + vec[1], duration=0.35, hold_end=0.1,
                          ease="out", observe=observe, timeout=timeout, token=token)

    def back(self, observe: Optional[Box | bool] = None, timeout: float = 2.0, token: Optional[int] = None) -> Action:
        """The system 'back' gesture: swipe right from the left edge of the screen."""
        f = self.latest()
        W, H = f.size
        return self.swipe(1, H * 0.5, W * 0.45, H * 0.5, duration=0.3, observe=observe, timeout=timeout, token=token)

    def button(self, name: str = "home", observe: Optional[Box | bool] = None, timeout: float = 2.0,
               token: Optional[int] = None) -> Action:
        """Hardware button: home, lock, volume-up, volume-down, mute. ('lock' turns the screen off.)"""
        def go():
            self._t.button(name); self._mark()
        return self._gesture("button", go, observe, timeout, {"name": name}, gen=token)

    def home(self, observe: Optional[Box | bool] = None, timeout: float = 2.0, token: Optional[int] = None) -> Action:
        return self.button("home", observe, timeout, token=token)

    def key(self, combo: str, observe: Optional[Box | bool] = None, timeout: float = 2.0,
            token: Optional[int] = None) -> Action:
        """A key or combo on the hardware keyboard: 'enter', 'esc', 'cmd+a', 'cmd+space', 'backspace'."""
        usages = _key_usages(combo)

        def go():
            mods = [u for u in usages if u >= 0xE0]
            if mods:
                self._web_post("/key", {"usages": mods})
                time.sleep(0.03)
            self._web_post("/key", {"usages": usages})
            time.sleep(0.05)
            self._web_post("/key", {"usages": []})
        return self._gesture("key", go, observe, timeout, {"key": combo}, touch=False, gen=token)

    def type_text(self, text: str, keys: bool = False, observe: Optional[Box | bool] = None,
                  timeout: float = 2.0, token: Optional[int] = None) -> Action:
        """Type into the focused field. Default: put TEXT on the device clipboard, then Cmd+V (works with any
        language and input method; replaces the clipboard). KEYS=True: press keys one by one (ASCII only; an
        active Chinese input method may turn letters into pinyin). The text itself is never logged."""
        from pymobiledevice3.remote.core_device import hid_service as h
        if keys and not all(ch in h.ASCII_TO_HID for ch in text):
            raise ValueError("keys=True types ASCII only; use the default paste for other text")
        v = _key_usages("cmd+v")

        def go():
            post = self._web_post
            if keys:
                for ch in text:
                    self._check_cancel()
                    usage, shift = h.ASCII_TO_HID[ch]
                    if shift:
                        post("/key", {"usages": [h.KEY_LEFT_SHIFT]})
                    post("/key", {"usages": [h.KEY_LEFT_SHIFT, usage] if shift else [usage]})
                    time.sleep(0.02)
                    post("/key", {"usages": []})
                return
            c2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:                                       # /clipboard is a one-shot endpoint: its own connection
                c2.request("POST", "/clipboard", body=json.dumps({"text": text}).encode(),
                           headers={"Content-Type": "application/json", "Connection": "close"})
                r = c2.getresponse()
                r.read()
                if r.status != 200:
                    raise ControlError(f"/clipboard answered {r.status}; nothing pasted")
            except (OSError, http.client.HTTPException) as e:
                raise ControlError(f"/clipboard: {type(e).__name__}; nothing pasted") from None
            finally:
                c2.close()
            time.sleep(0.05)
            post("/key", {"usages": v[:1]})
            time.sleep(0.03)
            post("/key", {"usages": v})
            time.sleep(0.05)
            post("/key", {"usages": []})

        return self._gesture("type", go, observe, timeout, {"chars": len(text), "keys": keys}, touch=False,
                             gen=token)

    def rotate(self, direction: str = "right", timeout: float = 4.0, token: Optional[int] = None) -> dict:
        """Turn the device's interface 90 degrees ('left' = counter-clockwise, 'right' = clockwise), as if the
        device were turned (works with the orientation lock on). Waits until frames show the new orientation.
        Returns the device's reply plus the new frame's rotation and size."""
        if direction not in ("left", "right"):
            raise ValueError("direction is 'left' or 'right'")
        gen = self._gen if token is None else token
        self._ready_to_act()
        with self._act, input_lock(self.port).acquire(timeout=30, cancelled=lambda: self._gen != gen):
            with self._state:
                if self._gen != gen:
                    raise Cancelled("cancelled before sending; nothing sent")
            self._ready_to_act()
            before = self.latest()
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                c.request("POST", "/rotate", body=json.dumps({"direction": direction}).encode(),
                          headers={"Content-Type": "application/json", "Connection": "close"})
                r = c.getresponse()
                body = r.read()
            except (OSError, http.client.HTTPException) as e:
                raise ControlError(f"/rotate: {type(e).__name__}; outcome unknown, not repeated") from None
            finally:
                c.close()
            if r.status != 200:
                raise ControlError(f"/rotate answered {r.status}")
            out = json.loads(body or b"{}")
        deadline = time.monotonic() + timeout
        f = before
        while time.monotonic() < deadline:
            try:
                f = self._stream.wait_frame(f.seq, timeout=0.3)
            except FrameTimeout:
                continue
            if f.rotation != before.rotation or f.size != before.size:
                break
        out.update({"rotation": f.rotation, "size": list(f.size), "turned": f.size != before.size})
        return out

    def _sleep(self, secs: float):
        end = time.monotonic() + secs
        while True:
            self._check_cancel()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.02))

    def _sleep_until(self, t: float):
        self._sleep(max(0.0, t - time.monotonic()))

    # ---- apps and links (CoreDevice; opened on first use) ---------------------------------------------------
    def open_app(self, name: str) -> dict:
        """Open an app by display name or bundle id (no screen reading)."""
        self._ready_to_act()
        return _bridge(self).call("open_app", name)

    def open_url(self, url: str) -> dict:
        self._ready_to_act()
        return _bridge(self).call("open_url", url)


class _Watcher(threading.Thread):
    """Wait for a change in AREA in the background (timeout counted from the gesture's start)."""

    def __init__(self, dev: Device, area, base: Frame, t_min: float, gen: int):
        super().__init__(name="phone-watch", daemon=True)
        self.dev, self.area, self.base, self.t_min, self.gen = dev, area, base, t_min, gen
        self.stop = threading.Event()               # set by the gesture's owner when its time is up
        self.frame: Optional[Frame] = None
        self.state: Optional[dict] = None
        self.start()

    def run(self):
        try:
            self.frame = self.dev._watch(self.area, self.base, self.t_min, 3600, stop=self.stop, gen=self.gen)
        except FrameTimeout as e:
            self.state = e.state
        except Exception as e:  # noqa: BLE001  (cancelled, closed)
            self.state = {"state": "error", "error": type(e).__name__}


# ---- helpers that need a CoreDevice tunnel (reuse phone_control.service.Phone) ----------------------------------------------
def _require_runtime():
    """A clear message instead of a bare ModuleNotFoundError deep inside the stream code."""
    import importlib.util
    missing = [m for m in ("av", "numpy", "PIL", "psutil", "pymobiledevice3") if importlib.util.find_spec(m) is None]
    if missing:
        import sys
        raise ImportError(f"phone_control needs {', '.join(missing)} in this Python ({sys.executable}); run the "
                          f"project's install.ps1, or use its .venv\\Scripts\\python.exe, or "
                          f"`pip install -e <project>` in your own environment")


def _import_phone():
    """phone_control.service (the CoreDevice tunnel for open_app / open_url). The Phone's own lazy imports of the
    project's modules (study, ...) need the project folder on sys.path: it is appended, never put first,
    so a module of the calling program with the same name is neither shadowed nor used."""
    import sys
    from ._server import ROOT
    if str(ROOT) not in sys.path:
        sys.path.append(str(ROOT))
    from . import service
    return service


class _Bridge:
    """A background event loop holding service.Phone(stream=False): tunnel, app service, Indigo HID."""

    def __init__(self, serial: Optional[str]):
        import asyncio
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="phone-bridge", daemon=True)
        self.thread.start()
        phone = _import_phone()
        self.p = phone.Phone(serial, stream=False)
        self._run(self.p.__aenter__(), 60)

    def _run(self, coro, timeout: float):
        import asyncio
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, name: str, *args, timeout: float = 30):
        return self._run(getattr(self.p, name)(*args), timeout)

    def close(self):
        try:
            self._run(self.p.__aexit__(None, None, None), 15)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)


def _bridge(dev: Device) -> _Bridge:
    b = getattr(dev, "_br", None)
    if b is None:
        b = dev._br = _Bridge(dev._stream.server.serial)
        orig = dev.close

        def close():
            try:
                b.close()
            except Exception:  # noqa: BLE001
                pass
            return orig()
        dev.close = close
    return b


def _snapshot(serial: Optional[str], timeout: float) -> Frame:
    import asyncio
    import io

    async def go():
        from PIL import Image
        from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
        from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
        tun = PreferredRsdTunnel(serial=serial)
        rsd = await tun.aopen()
        try:
            async with ScreenCaptureService(rsd) as svc:
                png = (await svc.capture_screenshot())["image"]
        finally:
            await tun.aclose()
        return Image.open(io.BytesIO(png)).convert("RGB")
    img = asyncio.run(asyncio.wait_for(go(), timeout))
    return Frame.from_image(img, source="screenshot")


__all__ = ["Device", "Frame", "Action", "FrameTimeout", "StreamError", "StaleFrame", "ControlError",
           "ReadOnlyError", "Cancelled", "RegionSample", "RegionWatch", "RegionError"]
