"""`phone live ...` (through the phone service, which keeps the stream open) and `python -m phone_control ...`
(standalone: attaches to a running stream or starts its own for the one command).

Coordinates are pixels of the visible picture (see `live shot`, whose grid is labelled in those pixels).
"""
from __future__ import annotations

import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

from .device import Action, Cancelled, ControlError, Device, StaleFrame
from .frame import Frame
from .stream import FrameTimeout

HELP = """phone live COMMAND   (pixels of the visible picture; origin top-left; boxes are x1 y1 x2 y2, x2/y2 excluded)
  state                          live / still / stalled / reconnecting, frames per second, size, rotation
  shot [BOX] [--out PATH] [--no-grid] [--max PX]
                                 save the newest frame (or BOX of it) as PNG: a new file for this request only
                                 (its "path"; read that path, never a shared file) unless --out PATH is given; the
                                 grid is labelled in screen pixels. Prints "frame": N, the reference for taps
                                 (a random number made by this service; "seq" is the stream's frame number)
  ref N                          is reference N (and its picture file) still valid here? why not
  tap X Y [--frame N] [--hold S] [--confirm] [--no-wait] [--settle] [--shot]
                                 one tap, checked right before sending against reference N (default: the newest
                                 shot / locate): refused if the screen turned, the stream reconnected, or the
                                 picture under the point changed; or if the text under the point looks like
                                 delete/pay/send (repeat with --confirm only after the user said yes).
                                 Prints when the change showed. --settle: also wait until the screen is still;
                                 --shot: then save a new shot (and make it the reference) in the same call
  long-press X Y [S] | swipe X1 Y1 X2 Y2 [--secs S] [--hold-start S] [--hold-end S] [--ease out]  (also --frame N)
                                 --ease out: slow down before lifting, so a list stops where the finger stops
  scroll down|up|left|right [AMOUNT] | back | home | key COMBO | type TEXT [--keys]
                                 scroll stops where the finger stops (AMOUNT 0.35 = about a fifth of the screen);
                                 explicit gestures: no frame needed, nothing sent to a model;
                                 all gestures take --settle / --shot / --no-wait
  wait-change [BOX] [--timeout S]  first new frame whose BOX differs from now
  still [BOX] [--quiet S] [--timeout S]  wait until BOX stops changing (animations done); use instead of sleeps
  watch BOX [--secs S]           list the changes of BOX for S seconds (default 10)
  locate TARGET [BOX] [--tap] [--settle] [--shot]
                                 optional DeepSeek vision (paid, sends the picture): where TARGET is in the newest
                                 frame, which becomes the reference (tap X Y --frame N). --tap: tap the answer
                                 at once, checked against that same frame
  cancel                         stop the running gesture / wait / locate; queued gestures are dropped unsent
"""

KEEP_REFS = 16
KEEP_SHOTS, SHOT_MAX_AGE = 16, 15 * 60      # automatic shot files: the newest 16, none older than 15 minutes
SHOT_PREFIX = "shot-"


def _opt(args: list[str], flag: str, default=None, conv=str):
    if flag in args:
        i = args.index(flag)
        v = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
        return conv(v) if v is not None else default
    return default


def _flag(args: list[str], flag: str) -> bool:
    if flag in args:
        args.remove(flag)
        return True
    return False


def _box(vals: list[str]) -> Optional[tuple[int, int, int, int]]:
    if len(vals) >= 4:
        return tuple(int(round(float(v))) for v in vals[:4])
    return None


def _wall(t_mono: float) -> float:
    return round(time.time() - (time.monotonic() - t_mono), 3)


def _act_out(a: Action) -> dict:
    out = {"sent": a.kind, "outcome": a.info.get("outcome", "sent"), "submit_ms": a.submit_ms,
           "gesture_ms": a.gesture_ms,
           "_t": {"sent": _wall(a.t_sent), "seen": round(a.after.wall, 3) if a.after is not None else None}}
    if a.after is not None:
        out["changed_after_ms"] = a.result_ms
        out["seen_seq"] = a.after.seq
    elif "observe" in a.info:
        out["changed_after_ms"] = None
        out["no_change_seen"] = a.info["observe"]["state"]
    return out


def shot_dir() -> Path:
    """Where automatic shots go: logs/live-shots in the project, else a per-user temp folder."""
    from ._server import ROOT
    d = ROOT / "logs"
    d = d / "live-shots" if d.is_dir() else Path(tempfile.gettempdir()) / "phone-control" / "shots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cleanup_shots(keep: int = KEEP_SHOTS, max_age: float = SHOT_MAX_AGE) -> int:
    """Remove automatic shot files (only ours: shot-*.png in shot_dir()) beyond the newest KEEP or older than
    MAX_AGE seconds. Paths given with --out are never touched."""
    d = shot_dir()
    now = time.time()
    files = []
    for p in d.glob(SHOT_PREFIX + "*.png"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            pass
    # newest first by creation: the name carries the creation time to the nanosecond (file times can tie for
    # shots taken in the same tick, and a tie must not let a newer file go before an older one)
    files.sort(key=lambda t: t[1].name, reverse=True)
    gone = 0
    for i, (mt, p) in enumerate(files):
        if i >= keep or now - mt > max_age:
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def _auto_shot_path() -> Path:
    ns = time.time_ns()
    stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(ns // 1_000_000_000))
    return shot_dir() / f"{SHOT_PREFIX}{stamp}-{ns % 1_000_000_000:09d}-{secrets.token_hex(6)}.png"


def save_shot(f: Frame, box=None, out: Optional[Path] = None, grid: bool = True, max_px: int = 1600) -> dict:
    """Write the picture to a temporary file in the target folder, then move it into place (a reader never sees
    half a file). Without OUT: a new file named for this request only."""
    from PIL import ImageDraw
    img = (f.crop(box) if box else f.image()).convert("RGB")
    ox, oy = (box[0], box[1]) if box else (0, 0)
    scale = min(1.0, max_px / max(img.size))
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    if grid:
        d = ImageDraw.Draw(img)
        W, H = (box[2] - box[0], box[3] - box[1]) if box else f.size
        step = 100 if max(W, H) <= 1200 else 200
        for gx in range((ox // step + 1) * step, ox + W, step):
            x = (gx - ox) * scale
            d.line([(x, 0), (x, img.height)], fill=(255, 0, 0), width=1)
            d.text((x + 2, 2), str(gx), fill=(255, 0, 0))
        for gy in range((oy // step + 1) * step, oy + H, step):
            y = (gy - oy) * scale
            d.line([(0, y), (img.width, y)], fill=(255, 0, 0), width=1)
            d.text((2, y + 2), str(gy), fill=(255, 0, 0))
    auto = out is None
    out = _auto_shot_path() if auto else Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=out.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        if out.suffix.lower() == ".png":
            img.save(tmp, "PNG", compress_level=1)
        else:
            img.save(tmp, "JPEG", quality=85)
        for i in range(20):
            try:
                os.replace(tmp, out)
                break
            except PermissionError:               # another program has the old file open for a moment
                if i == 19:
                    raise
                time.sleep(0.01 * (i + 1))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if auto:
        _legacy_link(out)
        cleanup_shots()
    return {"path": str(out), "seq": f.seq, "screen": list(f.size), "box": list(box) if box else None,
            "image_scale": round(scale, 4), "age_ms": round(f.age * 1000), "degraded": f.degraded,
            "grid": "labels are screen pixels" if grid else None}


def _legacy_link(shot: Path):
    """Old callers read logs/live.png after `live shot`: point it at the newest automatic shot (a hard link,
    replaced atomically: no copy, no half file). New callers read the returned path instead."""
    legacy = shot.parent.parent / "live.png"
    if shot.parent.name != "live-shots" or not legacy.parent.is_dir():
        return
    tmp = legacy.with_name(f"live.png.{secrets.token_hex(4)}.tmp")
    try:
        os.link(shot, tmp)
        for i in range(20):
            try:
                os.replace(tmp, legacy)
                return
            except PermissionError:
                time.sleep(0.01 * (i + 1))
    except OSError:
        pass
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def danger_under(f: Frame, x: float, y: float, read: Callable) -> Optional[str]:
    """Text under the point that looks like delete / pay / send (local OCR of a small area, ~0.1 s)."""
    from .safety import is_dangerous
    W, H = f.size
    box = (max(0, int(x) - 320), max(0, int(y) - 90), min(W, int(x) + 320), min(H, int(y) + 90))
    crop = f.crop(box)
    for it in read(crop):
        bw, bh = crop.size
        cx, cy = box[0] + it["x"] * bw, box[1] + it["y"] * bh
        w, h = it["w"] * bw, it["h"] * bh
        if abs(cx - x) <= w / 2 + 12 and abs(cy - y) <= h / 2 + 12:
            word = is_dangerous(it["text"])
            if word:
                return f"{it['text']} ({word})"
    return None


def _keep_ref(ctx: dict, f: Frame, path: Optional[str] = None) -> int:
    """Remember F as a reference for later taps and return its number: a random positive integer (< 2**53, unique
    among the kept ones) made by this service, so a number from another service or an earlier run of it cannot
    match. Only a light copy is kept (geometry + luma plane, shared by every reference to the same frame). The
    newest becomes the default."""
    refs = ctx.setdefault("refs", {})
    while True:
        n = secrets.randbelow((1 << 53) - 1) + 1
        if n not in refs:
            break
    refs[n] = {"frame": f.reference(), "seq": f.seq, "t": time.time(), "path": path}
    while len(refs) > KEEP_REFS:
        refs.pop(next(iter(refs)))
    ctx["ref"] = n
    return n


def _ref_for(ctx: dict, want: Optional[int]) -> Optional[Frame]:
    refs = ctx.get("refs") or {}
    if want is not None:
        cleanup_shots()
        e = refs.get(want)
        if e is None:
            raise StaleFrame(f"reference {want} is not known here (this service keeps its last {KEEP_REFS} shot / "
                             f"locate references; numbers from another or a restarted service, or older ones, are "
                             f"refused, never replaced by the newest picture); take a new shot")
        return e["frame"]
    e = refs.get(ctx.get("ref"))
    return e["frame"] if e else None


def ref_status(ctx: dict, n: int) -> dict:
    """Reference N and its picture file, each checked on its own."""
    cleanup_shots()
    e = (ctx.get("refs") or {}).get(n)
    out = {"ref": n, "valid": e is not None}
    if e is None:
        out["reason"] = (f"not among this service's last {KEEP_REFS} references (expired, from another or a "
                         f"restarted service, or never made here)")
        return out
    out.update({"seq": e["seq"], "age_s": round(time.time() - e["t"], 1)})
    p = e.get("path")
    if p:
        try:
            age = time.time() - Path(p).stat().st_mtime
            auto = Path(p).parent == shot_dir() and Path(p).name.startswith(SHOT_PREFIX)
            out["path"] = p
            out["path_valid"] = not (auto and age > SHOT_MAX_AGE)
            if not out["path_valid"]:
                out["path_reason"] = "older than 15 minutes (will be removed)"
        except OSError:
            out.update({"path": p, "path_valid": False, "path_reason": "the file was removed (only the newest "
                                                                        f"{KEEP_SHOTS} automatic shots are kept)"})
    return out


def _not_sent(e: Exception) -> dict:
    return {"error": f"not sent: {e}", "outcome": "not_sent"}


def _cancelled(e: Cancelled) -> dict:
    sent = bool(getattr(e, "sent", False))
    return {"error": f"{e}", "cancelled": True, "sent": sent, "outcome": "sent_interrupted" if sent else "not_sent"}


def _control_failed(e: ControlError) -> dict:
    sent = getattr(e, "sent", None)
    return {"error": str(e), "sent": sent,
            "outcome": "not_sent" if sent is False else "sent_unknown",
            "note": None if sent is False else "outcome unknown: read the screen back, do not repeat the gesture"}


def _after(dev: Device, a: Action, out: dict, ctx: dict, settle: bool, shot: bool) -> dict:
    """Optional read-back in the same call: wait until the screen is still, then save a new reference shot."""
    if settle or shot:
        try:
            f = dev.wait_still(quiet=0.3, timeout=4.0)
            out["settled_ms"] = round((time.monotonic() - a.t_sent) * 1000)
            if "_t" in out:
                out["_t"]["settled"] = round(time.time(), 3)
        except FrameTimeout as e:
            f = dev.latest()
            out["settled_ms"] = None
            out["still_moving"] = e.state["state"]
        if shot:
            r = save_shot(f)
            n = _keep_ref(ctx, f, r["path"])
            out["shot"] = {"path": r["path"], "frame": n, "seq": r["seq"], "screen": r["screen"],
                           "image_scale": r["image_scale"]}
    return out


def run(dev: Device, args: list[str], ctx: dict, token: Optional[int] = None) -> object:
    """One `live` command. CTX persists between calls (references, an OCR reader). TOKEN: the Device's cancel
    generation when the request was accepted (Device.token()); a cancel since then drops its gestures unsent."""
    args = list(args)
    token = dev.token() if token is None else token
    if not args or args[0] in ("help", "-h", "--help"):
        return HELP
    cmd, args = args[0], args[1:]
    if cmd == "state":
        out = dev.state()
        f = dev._stream.latest()
        out.update(dev.stats())
        if f is not None:
            out.update({"size": list(f.size), "orientation": f.orientation, "frame_age_ms": round(f.age * 1000)})
        return out
    if cmd == "shot":
        out_path = _opt(args, "--out")
        max_px = _opt(args, "--max", 1600, int)
        grid = not _flag(args, "--no-grid")
        f = dev.latest()
        r = save_shot(f, _box(args), Path(out_path) if out_path else None, grid, max_px)
        n = _keep_ref(ctx, f, r["path"])
        r["frame"] = n
        r["tap_with"] = f"--frame {n}"
        return r
    if cmd == "ref":
        try:
            return ref_status(ctx, int(args[0]))
        except (IndexError, ValueError):
            return {"error": "ref N"}
    if cmd == "wait-change":
        timeout = _opt(args, "--timeout", 5.0, float)
        base = dev.latest()
        t0 = time.monotonic()
        try:
            f = dev.wait_change(_box(args), since=base, timeout=timeout)
        except FrameTimeout as e:
            return {"changed": False, "waited_s": round(time.monotonic() - t0, 2), "state": e.state["state"]}
        return {"changed": True, "after_ms": round((f.t_recv - t0) * 1000), "seq": f.seq,
                "share": round(dev.changed(_box(args), base, f), 4)}
    if cmd == "still":
        quiet = _opt(args, "--quiet", 0.3, float)
        timeout = _opt(args, "--timeout", 5.0, float)
        t0 = time.monotonic()
        try:
            f = dev.wait_still(_box(args), quiet=quiet, timeout=timeout)
        except FrameTimeout as e:
            return {"still": False, "waited_s": round(time.monotonic() - t0, 2), "state": e.state["state"]}
        return {"still": True, "waited_ms": round((time.monotonic() - t0) * 1000), "seq": f.seq}
    if cmd == "watch":
        secs = _opt(args, "--secs", 10.0, float)
        box = _box(args)
        events, base = [], dev.latest()
        end = time.monotonic() + secs
        while time.monotonic() < end:
            try:
                f = dev.wait_change(box, since=base, timeout=end - time.monotonic())
            except FrameTimeout:
                break
            events.append({"t": round(secs - (end - time.monotonic()), 2), "seq": f.seq,
                           "share": round(dev.changed(box, base, f), 4)})
            base = f
        return {"box": list(box) if box else None, "secs": secs, "changes": events, "state": dev.state()["state"]}
    confirm = _flag(args, "--confirm")
    nowait = _flag(args, "--no-wait")
    settle = _flag(args, "--settle")
    want_shot = _flag(args, "--shot")
    observe = None if nowait else True

    if cmd == "locate":
        return _locate(dev, args, ctx, confirm, observe, settle, want_shot, token)

    # ---- gestures ---------------------------------------------------------------------------------------
    try:
        want = _opt(args, "--frame", None, int)
    except ValueError:
        return {"error": "not sent: --frame takes the reference number printed by `live shot` / `live locate`",
                "outcome": "not_sent"}
    try:
        dev.check_token(token)
        shot = _ref_for(ctx, want) if cmd in ("tap", "long-press", "swipe") else None
        if cmd in ("tap", "long-press"):
            x, y = float(args[0]), float(args[1])
            if not confirm:
                d = _danger(dev, ctx, x, y)
                if d:
                    return d
                dev.check_token(token)                 # cancelled while the text was read: nothing sent
            if cmd == "tap":
                hold = _opt(args, "--hold", 0.02, float)
                a = dev.tap(x, y, frame=shot, hold=hold, observe=observe, timeout=1.5, token=token)
            else:
                secs = float(args[2]) if len(args) > 2 else 0.8
                a = dev.long_press(x, y, seconds=secs, frame=shot, observe=observe, timeout=1.5, token=token)
        elif cmd == "swipe":
            secs = _opt(args, "--secs", 0.3, float)
            hs = _opt(args, "--hold-start", 0.0, float)
            he = _opt(args, "--hold-end", 0.0, float)
            ease = _opt(args, "--ease", "linear")
            v = [float(a) for a in args[:4]]
            a = dev.swipe(*v, duration=secs, hold_start=hs, hold_end=he, frame=shot, observe=observe, timeout=1.5,
                          ease=ease, token=token)
        elif cmd == "scroll":
            a = dev.scroll(args[0] if args else "down", float(args[1]) if len(args) > 1 else 0.35,
                           observe=observe, timeout=1.5, token=token)
        elif cmd == "back":
            a = dev.back(observe=observe, timeout=1.5, token=token)
        elif cmd == "home":
            a = dev.home(observe=observe, timeout=1.5, token=token)
        elif cmd == "key":
            a = dev.key(args[0], observe=observe, timeout=1.5, token=token)
        elif cmd == "type":
            keys = _flag(args, "--keys")
            a = dev.type_text(" ".join(args), keys=keys, observe=observe, timeout=1.5, token=token)
        else:
            raise ValueError(f"unknown live command {cmd!r}; see `phone live help`")
    except StaleFrame as e:
        return _not_sent(e)
    except Cancelled as e:
        return _cancelled(e)
    except ControlError as e:
        return _control_failed(e)
    out = _act_out(a)
    if shot is not None:
        out["checked_against"] = want if want is not None else ctx.get("ref")
        out["checked_seq"] = shot.seq
    try:
        return _after(dev, a, out, ctx, settle, want_shot)   # a reference stays: a later tap is checked against it
    except Cancelled as e:                                 # cancelled during the read-back: the gesture was sent
        out.update({"cancelled_readback": True, "note": f"{e}"})
        return out


def _danger(dev: Device, ctx: dict, x: float, y: float) -> Optional[dict]:
    read = ctx.get("ocr")
    if read is None:
        return None
    d = danger_under(dev.latest(), x, y, read)
    if d:
        return {"blocked": f"'{d}' looks like a delete/pay/send action. Ask the user in chat; only "
                           f"after they say yes, repeat with --confirm"}
    return None


def _locate(dev: Device, args: list[str], ctx: dict, confirm: bool, observe, settle: bool, want_shot: bool,
            token: Optional[int] = None):
    """DeepSeek locate on the newest frame (kept as a reference); `cancel` drops a late answer at once (the request
    itself finishes in the background and is billed); --tap taps the answer checked against that frame."""
    from .vision import locate_async
    do_tap = _flag(args, "--tap")
    if not args:
        return {"error": "locate TARGET [BOX]"}
    token = dev.token() if token is None else token
    box = _box(args[1:]) if len(args) > 1 else None
    f = dev.latest()
    seq = _keep_ref(ctx, f)
    ev = dev.cancel_event()
    if dev.token() != token:                          # cancelled before the request: nothing is sent or billed
        return {"found": False, "reason": "cancelled", "frame": seq, "seq": f.seq, "outcome": "not_sent"}
    t0 = time.monotonic()
    fut = locate_async(f, args[0], region=box, cancel=ev)
    while not fut.done():
        if ev.wait(0.02):
            return {"found": False, "reason": "cancelled", "frame": seq, "seq": f.seq, "outcome": "not_sent",
                    "note": "the request may still finish in the background; it is billed and its answer dropped"}
    r = fut.result()
    out = r.as_dict()
    out["frame"], out["seq"] = seq, f.seq
    if not (do_tap and r.found):
        if r.found:
            out["tap_with"] = f"tap {r.x} {r.y} --frame {seq}"
        return out
    out["locate_ms"] = round((time.monotonic() - t0) * 1000)
    try:
        dev.check_token(token)
        if not confirm:
            d = _danger(dev, ctx, r.x, r.y)
            if d:
                out.update(d)
                return out
            dev.check_token(token)
        a = dev.tap(r.x, r.y, frame=f, observe=observe, timeout=1.5, token=token)
    except StaleFrame as e:
        out.update(_not_sent(e))
        return out
    except Cancelled as e:
        out.update(_cancelled(e))
        return out
    except ControlError as e:
        out.update(_control_failed(e))
        return out
    out["tap"] = _act_out(a)
    out["_t"] = out["tap"].pop("_t")
    out["_t"]["located"] = _wall(t0 + out["locate_ms"] / 1000)
    out["tap"]["checked_against"] = seq
    try:
        return _after(dev, a, out, ctx, settle, want_shot)
    except Cancelled as e:
        out.update({"cancelled_readback": True, "note": f"{e}"})
        return out


def main(argv: list[str]) -> int:
    """python -m phone_control COMMAND ...  (standalone; no phone service needed)."""
    import json
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP.replace("phone live", "python -m phone_control"))
        return 0
    read_only = argv[0] in ("state", "shot", "wait-change", "still", "watch", "ref") or (argv[0] == "locate" and "--tap" not in argv)
    ctx: dict = {}
    ocr = None
    if (argv[0] in ("tap", "long-press") or (argv[0] == "locate" and "--tap" in argv)) and "--confirm" not in argv:
        from .ocr import OCR
        ocr = OCR()                            # the danger check reads the text around the point (~1 s start)
        ctx["ocr"] = ocr.read
    with Device.connect(read_only=read_only) as dev:
        out = run(dev, argv, ctx)
    if isinstance(out, dict):
        out.pop("_t", None)
    print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 1 if isinstance(out, dict) and ("error" in out or "blocked" in out) else 0
