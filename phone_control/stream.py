"""Read the shared screen stream into memory: one background thread decodes every access unit (HEVC needs
them all) and keeps only the newest frame. `latest()` and `wait_frame()` hand out that frame; a slow reader
simply skips frames (seq gaps) instead of building a backlog.

Framing of serve-web's /stream.bin (HTTP chunked): [4-byte BE length][1-byte type][payload]
  0 key, 1 delta, 2 key after a reset (rebuild the decoder): length-prefixed HEVC NAL units
  3 new decoder config JSON {codec, description, display:{width,height,rotation}}
  4 the display turned: JSON {rotation}       5 device silent / back: JSON {online}
"""
from __future__ import annotations

import collections
import contextlib
import itertools
import json
import os
import socket
import threading
import weakref
import time
from typing import Optional

from ._server import PORT, Server, StreamError, port_open
from .frame import Frame, _yuv_planes

_IDS = itertools.count(1)
DECODE_THREADS = int(os.environ.get("PHONE_DECODE_THREADS", "2"))
# decoder: auto (default) = the GPU's video decoder when one works (cuda, then d3d11va), else software;
# sw / cuda / d3d11va force one (a GPU decoder that fails falls back to software for the rest of the stream).
# Replay of the iPad-sized synthetic stream (2026-12-18, tests/bench_live.py decode): CPU per frame 5.8 ms
# (software, 2 threads) -> 0.65 ms (cuda) / 1.2 ms (d3d11va); time to the decoded frame 3.3 -> 1.7 / 2.3 ms.
DECODE = os.environ.get("PHONE_DECODE", "auto").lower()
_OPEN = weakref.WeakSet()       # this process's open Streams (see Stream.close)
_HW_ORDER = {"auto": ["cuda", "d3d11va"], "cuda": ["cuda"], "d3d11va": ["d3d11va"], "sw": []}
STILL_HEARTBEAT = 15.0     # serve-web sends a keyframe about every 10 s while the screen is still


class FrameTimeout(TimeoutError):
    """No new frame in time. `.state` tells why it is believed so: still / stalled / reconnecting / unknown."""

    def __init__(self, state: dict):
        super().__init__(f"no new frame ({state['state']})")
        self.state = state


class _SockReader:
    """readline / read over a socket with a short timeout, so close() can stop the reader thread at once (on
    Windows neither shutdown() nor close() from another thread wakes a blocking recv; makefile().close() even
    blocks behind it)."""

    def __init__(self, s: socket.socket, stop: threading.Event):
        self.s, self.stop, self.buf = s, stop, bytearray()
        s.settimeout(0.25)

    def _fill(self):
        while True:
            if self.stop.is_set():
                raise ConnectionError("closed")
            try:
                b = self.s.recv(1 << 18)
            except socket.timeout:
                continue                        # a still screen may send nothing for ~10 s
            if not b:
                raise ConnectionError("stream closed")
            self.buf += b
            return

    def readline(self) -> bytes:
        start = 0
        while True:
            i = self.buf.find(b"\n", start)
            if i >= 0:
                line = bytes(self.buf[:i + 1])
                del self.buf[:i + 1]
                return line
            start = len(self.buf)
            self._fill()

    def read(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


class Stream:
    def __init__(self, serial: Optional[str] = None, port: Optional[int] = None, launch: bool = True, server=None):
        self.server = server or Server(serial, port)
        self.port, self.launch = self.server.port, launch
        self._cond = threading.Condition()
        self._latest: Optional[Frame] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None
        self.display: Optional[tuple[int, int]] = None
        self.rotation = 0
        self.online: Optional[bool] = None
        self.connected = False
        self.closed = False
        self.error: Optional[str] = None
        self.how: Optional[str] = None          # "attached" or "launched"
        self.seq = 0
        self.last_frame_t = 0.0
        self.last_change = time.monotonic()
        self.n = collections.Counter()
        self.decoder: Optional[str] = None       # sw / cuda / d3d11va (the decoder in use)
        self._hw_failed: dict = {}               # GPU decoders that did not work on this stream, and why
        self._recent: collections.deque = collections.deque(maxlen=600)   # (t_recv, changed)
        self._decode_ms: collections.deque = collections.deque(maxlen=300)
        self._prev = None
        self.rotation_changed_t = 0.0
        self._boot = True                       # until this connection's first type-2 keyframe
        self._launched_t = 0.0
        self.on_reset: list = []                # callbacks when serve-web restarts its session (drops input)
        self.id = next(_IDS)                    # frames carry it: a frame from another Stream is never 'current'
        self.epoch = 0                          # +1 per (re)connection and per session reset; frames carry it
        self._first_sock: Optional[socket.socket] = None

    # ---- lifecycle ------------------------------------------------------------------------------------------
    def start(self, timeout: float = 30, on_server=None, fresh: bool = True) -> "Stream":
        t0 = time.monotonic()
        claim = getattr(self.server, "claim", None)
        # check / start the stream process and connect as its reader under one cross-process lock per port, so a
        # process that is just releasing it cannot count this reader as absent in between
        _OPEN.add(self)
        try:
            with (claim() if claim is not None else contextlib.nullcontext()):
                self.how = self.server.ensure(timeout=timeout, launch=self.launch)
                if self.how == "launched":
                    self._launched_t = time.monotonic()
                if on_server is not None:
                    on_server(self)
                try:
                    self._first_sock = self._open_stream()
                except OSError as e:
                    raise StreamError("start_failed", f"cannot connect to the stream ({type(e).__name__})") from None
        except BaseException:
            # nothing reads it: do not leave a stream process this call started (released after the lock)
            _OPEN.discard(self)
            self.closed = True
            if getattr(self.server, "owned", False):
                try:
                    self._release_server(self._others_here())
                except Exception:  # noqa: BLE001
                    pass
            raise
        self._thread = threading.Thread(target=self._run, name="phone-stream", daemon=True)
        self._thread.start()
        left = max(1.0, timeout - (time.monotonic() - t0))
        with self._cond:
            if not self._cond.wait_for(lambda: self._latest is not None or self.closed, timeout=left):
                st = self.state()
                self.close()
                raise StreamError("no_frames", f"connected but no frame arrived ({st['state']}; is the device "
                                               f"locked or asleep?)")
            # the first picture is serve-web's cached keyframe; wait (briefly) for the one asked for this reader:
            # on a still screen the encoder may ignore the request and serve-web restarts its session (~3 s)
            if fresh:
                self._cond.wait_for(lambda: self._latest.fresh or self.closed, timeout=min(6.0, left))
        return self

    def close(self) -> str:
        if self.closed:
            return "closed"
        self._stop.set()
        self.closed = True
        s = self._sock or self._first_sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        if self._thread is not None:
            self._thread.join(timeout=3)
        with self._cond:
            self._cond.notify_all()
        _OPEN.discard(self)
        # this process counts as a reader only while it still has another open stream on this port; leftover
        # input connections of closed Devices (keep-alive HTTP) do not keep the stream process running
        return self._release_server(self._others_here())

    def _others_here(self) -> bool:
        """Whether this process still has another open stream on this port (then it still counts as a reader)."""
        return any(o is not self and o.port == self.port and not o.closed for o in list(_OPEN))

    def _release_server(self, count_self: bool = False) -> str:
        import inspect
        if "count_self" in inspect.signature(self.server.release).parameters:
            return self.server.release(count_self=count_self)
        return self.server.release()            # a stand-in server without that argument

    # ---- reading --------------------------------------------------------------------------------------------
    def latest(self) -> Optional[Frame]:
        return self._latest

    def wait_frame(self, after: int = 0, timeout: Optional[float] = 5.0) -> Frame:
        """The newest frame with seq > AFTER; waits up to TIMEOUT (None: forever). Raises FrameTimeout."""
        with self._cond:
            ok = self._cond.wait_for(lambda: (self._latest is not None and self._latest.seq > after) or self.closed,
                                     timeout=timeout)
            if ok and not self.closed:
                return self._latest
        raise FrameTimeout(self.state())

    def state(self) -> dict:
        now = time.monotonic()
        since = now - self.last_frame_t if self.last_frame_t else None
        if self.closed:
            s = "closed"
        elif not self.connected:
            s = "reconnecting" if self.seq else "starting"
        elif self.online is False:
            s = "stalled"                       # serve-web says the device sends nothing
        elif since is not None and since < 1.0:
            s = "live"
        elif since is not None and since < STILL_HEARTBEAT:
            s = "still"                         # connected, keyframe heartbeat recent: the screen is not moving
        else:
            s = "unknown"                       # connected but not even the heartbeat came: no reliable signal
        f = self._latest
        return {"state": s, "epoch": self.epoch, "online": self.online, "fresh": None if f is None else f.fresh, "since_frame_s": None if since is None else round(since, 3),
                "still_for_s": round(now - self.last_change, 3), "seq": self.seq, "error": self.error}

    def stats(self) -> dict:
        now = time.monotonic()
        last1 = [c for t, c in self._recent if now - t <= 1.0]
        dm = sorted(self._decode_ms)
        return {"how": self.how, "frames": self.seq, "keyframes": self.n["key"], "reconnects": self.n["reconnect"],
                "decode_errors": self.n["decode_error"], "session_resets": self.n["reset"], "fps_1s": len(last1), "changing_fps_1s": sum(last1),
                "decode_ms_median": round(dm[len(dm) // 2], 2) if dm else None,
                "decoder": self.decoder, "decoder_fallbacks": dict(self._hw_failed),
                "display": self.display, "rotation": self.rotation}

    # ---- the reader thread ----------------------------------------------------------------------------------
    def _http_get(self, path: str, timeout: float = 8) -> tuple[int, bytes]:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        try:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
            data = b""
            while True:
                b = s.recv(65536)
                if not b:
                    break
                data += b
        finally:
            s.close()
        head, _, body = data.partition(b"\r\n\r\n")
        try:
            code = int(head.split(b" ", 2)[1])
        except (IndexError, ValueError):
            code = 0
        return code, body

    def _apply_config(self, cfg: dict):
        d = cfg.get("display") or {}
        if d.get("width") and d.get("height"):
            self.display = (int(d["width"]), int(d["height"]))
        if isinstance(d.get("rotation"), (int, float)):
            self._set_rotation(int(d["rotation"]))

    def _set_rotation(self, deg: int):
        deg %= 360
        if deg != self.rotation:
            self.rotation_changed_t = time.monotonic()
        self.rotation = deg

    def _fetch_config(self):
        deadline = time.monotonic() + 12
        while not self._stop.is_set() and time.monotonic() < deadline:
            try:
                code, body = self._http_get("/codec")
                if code == 200 and body:
                    self._apply_config(json.loads(body))
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.4)

    def _run(self):
        backoff = 0.5
        while not self._stop.is_set():
            try:
                self._fetch_config()
                self._read_stream()
                backoff = 0.5
            except Exception as e:  # noqa: BLE001  (reconnect after hiccups)
                if self._stop.is_set():
                    break
                self.error = f"{type(e).__name__}: {e}"[:200]
            self.connected = False
            if self._stop.is_set():
                break
            self.n["reconnect"] += 1
            with self._cond:
                self._cond.notify_all()
            # Never bypass the serial/transport check just because the port is
            # listening again. A different reader may have reclaimed it.
            while not self._stop.wait(backoff):
                backoff = min(backoff * 2, 3.0)
                try:
                    if not getattr(self.server, "wireless", False) and (port_open(self.port) or not self.launch):
                        break
                    claim = getattr(self.server, "claim", None)
                    with (claim() if claim is not None else contextlib.nullcontext()):
                        if self._stop.is_set():
                            return
                        self.how = self.server.ensure(timeout=30, launch=self.launch)
                        if self._stop.is_set():
                            return
                        self._first_sock = self._open_stream()
                        if self._stop.is_set():
                            self._first_sock.close()
                            return
                    break
                except Exception as e:  # noqa: BLE001
                    self.error = f"restart failed: {e}"[:200]

    def _new_codec(self):
        """A fresh HEVC decoder: the GPU's (see DECODE) unless it failed before on this stream, else software."""
        import av
        for kind in [k for k in _HW_ORDER.get(DECODE, _HW_ORDER["auto"]) if k not in self._hw_failed]:
            try:
                from av.codec.hwaccel import HWAccel
                c = av.CodecContext.create("hevc", "r", hwaccel=HWAccel(device_type=kind,
                                                                         allow_software_fallback=False))
                c.flags |= av.codec.context.Flags.low_delay
                self.decoder = kind
                return c
            except Exception as e:  # noqa: BLE001
                self._hw_failed[kind] = f"{type(e).__name__}: {e}"[:120]
        return self._sw_codec()

    def _sw_codec(self):
        import av
        c = av.CodecContext.create("hevc", "r")
        c.flags |= av.codec.context.Flags.low_delay
        # slice threads only (frame threads hold frames back). FFmpeg's default, one thread per core (24 here),
        # spent 10.4 ms CPU per frame for 1.9 ms wall; 2 threads: 7.2 ms CPU, 3.6 ms wall (replay of a recorded
        # iPad stream, 2026-12-17). PHONE_DECODE_THREADS=0 restores the default.
        c.thread_type = "SLICE"
        c.thread_count = DECODE_THREADS
        self.decoder = "sw"
        return c

    def _open_stream(self) -> socket.socket:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            s.sendall(b"GET /stream.bin HTTP/1.1\r\nHost: localhost\r\n\r\n")
        except OSError:
            s.close()
            raise
        return s

    def _read_stream(self):
        import av
        s, self._first_sock = self._first_sock, None
        if s is None:
            s = self._open_stream()
        self._sock = s
        try:
            f = _SockReader(s, self._stop)
            status = f.readline()
            if b" 200 " not in status + b" ":
                raise RuntimeError(f"stream answered {status[:40]!r}")
            while f.readline() not in (b"\r\n", b""):
                pass
            self._new_epoch()
            self.connected = True
            self.error = None
            # a server we started moments ago has nothing old cached: its first keyframe is current
            self._boot = not (self._launched_t and time.monotonic() - self._launched_t < 10)
            codec = self._new_codec()
            buf = bytearray()
            while not self._stop.is_set():
                line = f.readline()
                size = int(line.strip() or b"0", 16)
                if size == 0:
                    raise ConnectionError("stream ended")
                buf += f.read(size)
                f.readline()
                while len(buf) >= 5:
                    ln = int.from_bytes(buf[:4], "big")
                    if len(buf) < 4 + ln:
                        break
                    typ = buf[4]
                    payload = bytes(buf[5:4 + ln])
                    del buf[:4 + ln]
                    t_recv = time.monotonic()
                    if typ in (0, 1, 2):
                        if typ == 2:
                            codec = self._new_codec()
                            if self._boot:
                                self._boot = False      # the keyframe asked for this reader: current from here
                            else:
                                # serve-web restarted its session (and dropped input), even on the same TCP
                                # connection and the same picture size: a new epoch before the next frame is
                                # published, so positions read from older frames are refused
                                self.n["reset"] += 1
                                self._new_epoch()
                                for cb in list(self.on_reset):
                                    threading.Thread(target=cb, daemon=True).start()
                        codec = self._decode(codec, payload, typ != 1, t_recv)
                    elif typ == 3:
                        before = (self.display, self.rotation)
                        try:
                            self._apply_config(json.loads(payload))
                        except ValueError:
                            pass
                        if (self.display, self.rotation) != before and self.seq:
                            self._new_epoch()           # a new decoder configuration with another geometry
                        codec = self._new_codec()
                    elif typ == 4:
                        try:
                            self._set_rotation(int(json.loads(payload)["rotation"]))
                        except (ValueError, KeyError, TypeError):
                            pass
                    elif typ == 5:
                        try:
                            st = json.loads(payload)
                            self.online = bool(st.get("online"))
                        except ValueError:
                            pass
                        with self._cond:
                            self._cond.notify_all()
        finally:
            self._sock = None
            s.close()

    def _new_epoch(self):
        with self._cond:
            self.epoch += 1
            self._prev = None
            self._cond.notify_all()

    def _decode(self, codec, au: bytes, key: bool, t_recv: float):
        import av
        annexb, i = bytearray(), 0
        while i + 4 <= len(au):
            n = int.from_bytes(au[i:i + 4], "big")
            annexb += b"\x00\x00\x00\x01" + au[i + 4:i + 4 + n]
            i += 4 + n
        try:
            # one message is one whole access unit: decode it directly (a parser would hold it back)
            decoded = codec.decode(av.Packet(bytes(annexb)))
        except Exception as e:  # noqa: BLE001  (a broken reference: wait for the next keyframe on a fresh decoder)
            self.n["decode_error"] += 1
            kind = self.decoder if self.decoder not in (None, "sw") else None
            if kind is not None:
                # a GPU decoder that fails on a keyframe, or keeps failing, is not used again on this stream;
                # the keyframe is decoded again at once by the next decoder (no wait for the next keyframe)
                self._hw_errors = getattr(self, "_hw_errors", 0) + 1
                if key or self._hw_errors >= 3:
                    self._hw_failed[kind] = f"decode: {type(e).__name__}"[:120]
                    if key:
                        return self._decode(self._new_codec(), au, key, t_recv)
            return self._new_codec()
        t_dec = time.monotonic()
        self._decode_ms.append((t_dec - t_recv) * 1000)
        if decoded:
            self._hw_errors = 0
        for fr in decoded:
            self._publish(fr, key, t_recv, t_dec)
        return codec

    def _publish(self, fr, key: bool, t_recv: float, t_dec: float):
        import numpy as np
        disp = self.display or (fr.width, fr.height)
        rot = self.rotation
        # frames normally come in the panel's native orientation; a device that re-renders its buffer upright
        # sends frames whose shape no longer matches the panel: those need no turning
        if (fr.width > fr.height) != (disp[0] > disp[1]):
            disp, rot = (disp[1], disp[0]), 0
        changed = True
        planes = _yuv_planes(fr)
        if planes is not None:
            thumb = planes[0][::8, ::8].astype(np.int16)
            if self._prev is not None and self._prev.shape == thumb.shape:
                changed = int((np.abs(thumb - self._prev) > 18).sum()) >= 4
            self._prev = thumb
        frame = Frame(seq=self.seq + 1, t_recv=t_recv, t_decoded=t_dec, wall=time.time(), key=key, rotation=rot,
                      display=tuple(disp), fresh=not self._boot, epoch=self.epoch, origin=self.id, _av=fr)
        with self._cond:
            self.seq += 1
            self._latest = frame
            self.last_frame_t = t_recv
            if changed:
                self.last_change = t_recv
            self.n["key"] += key
            self._recent.append((t_recv, changed))
            self._cond.notify_all()
