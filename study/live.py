"""Read-only iPad camera loop: frames in, circled boxes out. Waits and reconnects on its own."""

import queue
import re
import time

from phone_control.frame import diff_score
from PIL import Image

from capture import Laser

class StableFrames:
    """Retain a settled view and sparse intermediate views during a fast scroll."""

    def __init__(self, events):
        self.events = events
        self.pending = None
        self.last_bridge = -1
        self.quiet_since = None
        self.thumb = None
        self.skipped = 0

    def update(self, pic, stamp, gray=None):
        # A swipe can move by an entire viewport before the next idle frame.
        # Keep the preceding clean sample on a large change, at most 6/s.
        if hasattr(pic, "resize"):
            import numpy as np

            import cv2 as cv
            # Reuse the laser's luma only for deciding when to retain a
            # viewport. The pending image and all OCR inputs stay full size.
            if gray is not None:
                thumb = cv.resize(gray, (120, 84), interpolation=cv.INTER_AREA)
            else:
                thumb = pic.resize((120, 84), Image.Resampling.BOX).convert("L")
            thumb = np.asarray(thumb, dtype=np.int16)[14:-4, 8:-8]
            # Continual sensor jitter can prevent the normal idle timeout
            # even after stabilization. Retain an anchor during a quiet run.
            # the same change measure as phone_control.still / Device.wait_still
            change = 0 if self.thumb is None else diff_score(thumb, self.thumb, 17)
            still = self.pending is not None and self.thumb is not None and change < 0.01
            if not still or self.quiet_since is None:
                self.quiet_since = stamp
            elif stamp - self.quiet_since >= 0.5:
                self.flush(stamp, force=True)
                self.quiet_since = stamp
            if (
                self.pending
                and self.thumb is not None
                and stamp - self.last_bridge >= 0.16
                and change > 0.095
            ):
                self.flush(stamp, force=True)
                self.last_bridge = stamp
            self.thumb = thumb
        self.pending = (pic, stamp)

    def flush(self, now, force=False):
        if self.pending is None or (not force and now - self.pending[1] < 0.32):
            return
        pic, stamp = self.pending
        try:
            if self.events.qsize() < 4:
                self.events.put_nowait((pic, None, stamp))
                self.pending = None
            elif force:
                self.skipped += 1
        except queue.Full:
            self.skipped += 1


def stabilize(reference, image):
    """Compensate only tiny global jitter supported by stationary paper texture."""
    if reference is None or reference.size != image.size or min(image.size) < 150:
        return image
    import cv2 as cv
    import numpy as np

    w, h = image.size
    if image.width > 1600:
        # Quick disqualification for large changes, preserving pixel-scale
        # jitter correction for near-identical frames.
        a0, b0 = [
            np.asarray(p.resize((150, 100), Image.Resampling.NEAREST).convert("L"))
            for p in (reference, image)
        ]
        delta = cv.absdiff(a0[1:], b0[1:])
        if cv.countNonZero(delta) == 0 or cv.mean(delta)[0] > 16:
            return image
    # Sample exactly the same 7-pixel lattice before converting to luma.
    # The centre of a 7-wide nearest-neighbour cell is its fourth pixel.
    y, x = max(4, h // 64), w // 12
    cols, rows = len(range(x, w - x, 7)), len(range(y, h - 8, 7))

    small = w * h < 400_000 or y < 5
    if small:
        gray = {id(p): np.asarray(p.convert("L")) for p in (reference, image)}

    def grid(pic, dx, dy):
        left, top = x + dx - 3, y + dy - 3
        if small:
            return gray[id(pic)][y + dy : h - 8 + dy : 7, x + dx : w - x + dx : 7]
        box = (left, top, left + 7 * cols, top + 7 * rows)
        return np.asarray(pic.resize((cols, rows), Image.Resampling.NEAREST, box).convert("L"))

    anchor = grid(reference, 0, 0)

    def distance(dx, dy):
        return cv.mean(cv.absdiff(anchor, grid(image, dx, dy)))[0]

    initial = distance(0, 0)
    if initial < 0.18:
        return image
    cost, dx, dy = initial, 0, 0
    if not small:
        # The 25 offset candidates sample the same pixel lattice. Convert the
        # candidate once and use the exact pixel centers from the original grid.
        lattice = np.asarray(image.convert("L"))
        def distance(dx, dy):
            sample = lattice[y + dy:y + dy + 7 * rows:7, x + dx:x + dx + 7 * cols:7]
            return cv.mean(cv.absdiff(anchor, sample))[0]
    # Retain the original lexicographic tie break and stop at the first exact match.
    for i in range(-2, 3):
        for j in range(-2, 3):
            if i or j:
                cost, dx, dy = min((cost, dx, dy), (distance(i, j), i, j))
            if not cost:
                break
        if not cost:
            break
    if cost < min(3.5, initial * 0.54):
        if image.mode != "RGB":
            result = image.copy()
            result.paste(image, (-dx, -dy))
            return result
        # Only the exposed edge strips need their original pixels.
        result = Image.new(image.mode, image.size, None)
        result.paste(image, (-dx, -dy))
        if dx:
            left, right = (w - dx, w) if dx > 0 else (0, -dx)
            result.paste(image.crop((left, 0, right, h)), (left, 0))
        if dy:
            top, bottom = (h - dy, h) if dy > 0 else (0, -dy)
            result.paste(image.crop((0, top, w, bottom)), (0, top))
        return result
    return image


def process_frame(detector, stable, events, image, stamp, geom=0, metric=None):
    if stable:
        stable.flush(stamp)
    image = stabilize(detector.base, image)
    tracking = getattr(detector, "frames", 0)
    hits = detector.feed_all(image, stamp, geom)
    if metric:
        if not tracking and detector.frames:
            metric("candidate")
        if getattr(detector, "reason", None):
            metric("laser_" + detector.reason, hits=len(hits))
    if stable and not detector.frames:
        stable.update(detector.base, stamp, detector.gray)
    if stable and detector.frames == 1:
        stable.flush(stamp, force=True)
    dropped = 0
    for hit in hits:
        try:
            events.put_nowait((*hit, stamp))
        except queue.Full:
            dropped += 1
    return dropped




def _unstick_stream(serial=None):
    """A screen stream that keeps giving no frames: stop it so the next connect starts a fresh one. Only this
    device's stream (its own port); a stream that serves another device is left alone."""
    try:
        from phone_control._server import _tree_top, find_server, kill_tree, served_udid, stream_port
        pr, cmd = find_server(stream_port(serial))
        udid = served_udid(cmd) if cmd else None
        if pr is not None and not (serial and udid and udid.lower() != serial.lower()):
            kill_tree(_tree_top(pr).pid)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def camera(events, stop, paused, *, serial=None, on_state=lambda phase, hint=None: None, metric=None):
    """Put (clean image, None, stamp) for settled views and (clean image, box, stamp) for circles into `events`.

    Never ends by itself: lock screen, unplugging, rotation or a stuck stream mean wait and reconnect."""
    from phone_control import Device, FrameTimeout

    metric = metric or (lambda *a, **k: None)
    failures = no_frames = 0
    while not stop.is_set():
        try:
            route = {"serial": serial, "roaming": True} if serial else {}
            with Device.connect(read_only=True, **route) as ipad:
                frame = ipad.wait_frame(timeout=10)
                failures = no_frames = 0
                area = (0, 0, *frame.size)
                geom = (frame.size, frame.rotation)
                detector = Laser()
                stable = StableFrames(events)
                with ipad.watch_region(area, min_share=0.00015, threshold=9, timeout=0.12) as watch:
                    first = frame.crop(area)
                    detector.feed(first, frame.t_recv, geom)
                    stable.update(detector.base, frame.t_recv)
                    on_state("observing")
                    metric("first_frame", size=list(frame.size))
                    last_received = frame.t_recv
                    offline = False
                    last_sample = 0
                    del frame, first
                    while not stop.is_set():
                        try:
                            s = next(iter(watch))
                        except FrameTimeout:
                            live = ipad.state()["state"] in ("live", "still")
                            if not live:
                                if not offline:
                                    offline = True
                                    on_state("waiting_frames")
                                    metric("disconnected")
                                continue
                            if offline:
                                offline = False
                                on_state("observing")
                                metric("restored")
                            if paused.is_set():
                                detector = Laser()
                                stable.pending = None
                                continue
                            current = ipad.latest()
                            if not current.fresh or current.t_recv <= last_received:
                                continue
                            if (current.size, current.rotation) != geom:
                                metric("rotated")
                                break
                            stable.flush(time.monotonic())
                            if getattr(detector, "frames", 0):
                                # A weak chroma tail can disappear below the region's luma threshold.
                                last_received = current.t_recv
                                if process_frame(detector, stable, events, current.crop(area),
                                                 current.t_recv, geom, metric):
                                    metric("overflow")
                            continue
                        except StopIteration:
                            break
                        if offline:
                            offline = False
                            on_state("observing")
                            metric("restored")
                        if paused.is_set():
                            stable.pending = None
                            detector = Laser()
                            continue
                        if s.t_recv <= last_received:
                            continue
                        last_received = s.t_recv
                        if (s.size, s.rotation) != geom:
                            metric("rotated")
                            break
                        if time.monotonic() - last_sample >= 5:
                            last_sample = time.monotonic()
                            metric("frame", age_ms=round((last_sample - s.t_recv) * 1000, 1),
                                   backlog=events.qsize(), skipped=stable.skipped)
                        if process_frame(detector, stable, events, s.image, s.t_recv, geom, metric):
                            metric("overflow")
        except Exception as exc:  # noqa: BLE001 - device backends raise vendor-specific errors
            failures += 1
            kind = getattr(exc, "kind", type(exc).__name__)
            metric("device_error", kind=kind, msg=str(exc)[:300])
            on_state("waiting_frames", device_hint(kind, str(exc)))
            if kind == "no_frames":
                no_frames += 1
                if no_frames >= 2 and _unstick_stream(serial):
                    metric("stream_restarted")
                    no_frames = 0
            stop.wait(min(10, 1 + failures))


def device_hint(kind, msg):
    text = f"{kind} {msg}".lower()
    if "busy" in text and "another program" in text:
        port = re.search(r"port (\d+)", text)
        return f"画面端口{' ' + port.group(1) if port else ''} 被其他程序占用，请关掉它"
    if "another device" in text:
        return "画面通道正在给另一台设备用，请关掉占用它的程序"
    if "no device" in text or "not found" in text or "no usb" in text:
        return "没找到 iPad，请插上数据线或确认无线已配对"
    return "等待画面中：iPad 锁屏或断开了，解锁或插好后自动继续"
