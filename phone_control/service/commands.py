"""Service side: one command -> the Phone; the request handler and the `phone serve` loop."""
from __future__ import annotations

from .base import *  # noqa: F401,F403
from . import Phone
from .client import clean_old_logs, list_devices, saved_device


AX_COMMANDS = {"screen", "state", "wait-name", "elements", "select", "expand"}
NO_WAKE = {"status", "apps", "storage", "clipboard", "press-button", "ax-off", "run", "shot", "live"}


async def dispatch(p: Phone, cmd: str, args: list[str]) -> Any:
    r = await _dispatch_guarded(p, cmd, args)
    if isinstance(r, dict) and "blocked" in r:
        p._log(f"已拦住 BLOCKED {cmd} {' '.join(args)}: {r['blocked'][:120]}")
    return r


async def _dispatch_guarded(p: Phone, cmd: str, args: list[str]) -> Any:
    """Run one command: wake the device if it is locked; if accessibility stalls (usually an open keyboard),
    press esc and try once more."""
    if cmd == "live":               # pixel gestures on the shared stream (phone_control): no wake, no full OCR
        return await live_command(p, args)
    if cmd not in NO_WAKE and os.environ.get("PHONE_AUTOWAKE", "1") != "0":
        err = await p.ensure_awake()
        if err:
            return err
    named_tap = cmd == "tap" and not (len(args) == 2 and _floats(args)) or cmd == "back"
    if cmd in AX_COMMANDS or named_tap:
        try:
            try:
                return await _dispatch(p, cmd, args)
            except Exception as e:  # noqa: BLE001
                # the inspector channel can close under us (app switch, another inspector session):
                # open a new one and try once more. Nothing was tapped if the channel was already closed.
                if "ConnectionTerminated" not in type(e).__name__ + str(e) and "channel is closed" not in str(e):
                    raise
                p._log(f"accessibility channel closed during {cmd}; reconnecting")
                if p._ax is not None:
                    await p._ax.close()
                    p._ax = None
                await asyncio.sleep(0.5)
                return await _dispatch(p, cmd, args)
        except TimeoutError:
            p._log(f"accessibility stalled during {cmd}; pressing esc (keyboard?)")
            await p.key("esc"); await asyncio.sleep(0.6)
            if p._ax is not None:
                await p._ax.close()
            try:
                return await _dispatch(p, cmd, args)
            except TimeoutError:
                return {"error": "读不到屏幕上的元素：键盘可能开着、或者有输入框在编辑。试试 `key esc` 或点一下空白处。"
                                 " / accessibility does not respond (keyboard open?)"}
    return await _dispatch(p, cmd, args)


async def live_command(p: Phone, args: list[str], arrived: Optional[float] = None,
                       token: Optional[int] = None) -> Any:
    """`phone live ...`: phone_control.cli on the service's own stream. The danger check reads only a small
    area around a tap point. TOKEN: the live Device's cancel generation when the request arrived (a cancel since
    then drops its gesture unsent). Timing marks (wall clock: command arrived, gesture sent, change seen, settled,
    answered) go to logs/live-timing.jsonl, never into the answer."""
    from phone_control import cli as _live
    arrived = arrived or getattr(p, "live_arrived", None) or time.time()
    if token is None:
        token = getattr(p, "live_token", None)
        p.live_token = None
    if "ocr" not in p.live_ctx:
        # the danger check before a tap reads text (RapidOCR, ~1 s to load): start it in the background
        # on the first `live` command, so the first tap does not wait for it
        task = p.live_ctx.get("ocr_task")
        if task is None:
            task = p.live_ctx["ocr_task"] = asyncio.ensure_future(p.get_ocr())
        if args and (args[0] in ("tap", "long-press") or (args[0] == "locate" and "--tap" in args)):
            p.live_ctx["ocr"] = (await task).read
    dev = p.live
    if token is not None and dev.token() != token and args and args[0] not in LIVE_FAST:
        out = {"error": "cancelled; nothing sent", "cancelled": True, "outcome": "not_sent"}   # e.g. during OCR start
    else:
        out = await asyncio.to_thread(_live.run, dev, args, p.live_ctx, token)
    if isinstance(out, dict):
        marks = out.pop("_t", None) or {}
        try:
            with open(LOG_DIR / "live-timing.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"cmd": args[0] if args else "", "arrived": round(arrived, 3), **marks,
                                    "answered": round(time.time(), 3)}) + "\n")
        except OSError:
            pass
    return out


async def _dispatch(p: Phone, cmd: str, args: list[str]) -> Any:
    args = list(args)
    confirm = _flag(args, "--confirm")
    f = lambda i: float(args[i])  # noqa: E731
    if cmd == "status":
        return await p.status()
    if cmd == "screen":
        return await p.screen()
    if cmd == "state":
        after = _opt(args, "--after")
        return await p.state(" ".join(args), after=after)
    if cmd == "wait-name":
        contains = _flag(args, "--contains")
        secs = float(args.pop()) if len(args) > 1 and _floats(args[-1:]) else 8
        return await p.wait_name(" ".join(args), secs, contains)
    if cmd == "look":                         # look [X1 Y1 X2 Y2] [--now]   --now: do not wait for a still screen
        now = _flag(args, "--now")
        return await p.look(region=tuple(map(float, args[:4])) if len(args) >= 4 else None, wait=not now)
    if cmd == "shot":                         # shot [--keep] [--still] [--ticks] [--region X1 Y1 X2 Y2]
        keep, still, ticks = _flag(args, "--keep"), _flag(args, "--still"), _flag(args, "--ticks")
        region = None
        if "--region" in args:
            i = args.index("--region")
            vals = args[i + 1:i + 5]
            if len(vals) != 4 or not _floats(vals):
                return {"error": "--region needs X1 Y1 X2 Y2 (fractions)"}
            region = tuple(map(float, vals))
            if not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1):
                return {"error": "--region: 0 <= X1 < X2 <= 1 and 0 <= Y1 < Y2 <= 1"}
        return await p.shot(keep=keep, still=still, region=region, ticks=ticks)
    if cmd == "elements":                     # elements [--walk]   --walk: also say whether the walk was complete
        walk = _flag(args, "--walk")
        caps = await p.ax.snapshot()
        if walk:
            return {"captions": caps, "walk_end": p.ax.walk_end, "repeats": p.ax.walk_repeats}
        return caps
    if cmd == "tap":
        if len(args) == 2 and _floats(args):
            moved = None if confirm else await p.screen_moved_since_shot(f(0), f(1))
            if moved:
                return {"error": f"not tapping: {moved}"}
            return await p.tap(f(0), f(1), force=confirm)
        nth = int(_opt(args, "--nth", 0)); after = _opt(args, "--after"); contains = _flag(args, "--contains")
        return await p.tap_name(" ".join(args), nth=nth, contains=contains, after=after, confirm=confirm)
    if cmd == "select":
        after = _opt(args, "--after")
        return await p.select(args, after=after)
    if cmd == "expand":
        after = _opt(args, "--after")
        return await p.expand(" ".join(args), after=after)
    if cmd == "ax-off":
        if p._ax is not None:
            await p._ax.close()
        return {"ax": "off"}
    if cmd == "tap-text":
        return await p.tap_text(args[0], nth=int(args[1]) if len(args) > 1 else 0, force=confirm)
    if cmd == "seek":
        return await p.seek(args[0], x=f(1) if len(args) > 1 else 0.5)
    if cmd == "wait":
        return await p.wait_text(args[0], timeout=f(1) if len(args) > 1 else 8) or {"not_found": args[0]}
    if cmd == "long-press":
        moved = await p.screen_moved_since_shot(f(0), f(1))
        if moved:
            return {"error": f"not pressing: {moved}"}
        return await p.long_press(f(0), f(1))
    if cmd == "swipe":
        return await p.swipe(f(0), f(1), f(2), f(3))
    if cmd == "drag":                         # drag X1 Y1 X2 Y2 [X3 Y3 ...] [--press S] [--hold S] [--seg S]
        press = float(_opt(args, "--press", 0)); hold = float(_opt(args, "--hold", 0.3))
        seg = float(_opt(args, "--seg", 0.5))
        if len(args) < 4 or len(args) % 2 or not _floats(args):
            return {"error": "drag needs X1 Y1 X2 Y2 [X3 Y3 ...] as screen fractions"}
        pts = [(float(args[i]), float(args[i + 1])) for i in range(0, len(args), 2)]
        if not all(0 <= v <= 1 for pt in pts for v in pt) or hold > 120 or press > 5:
            return {"error": "points must be 0..1, --hold at most 120 s, --press at most 5 s"}
        return await p.drag(pts, press=press, hold=hold, seg=seg)
    if cmd == "scroll":
        return await p.scroll(args[0] if args else "down", x=f(1) if len(args) > 1 else 0.5)
    if cmd == "back":
        return await p.back()
    if cmd == "home":
        return await p.home()
    if cmd == "press-button":                 # home | lock | volume-up | volume-down | mute (testing)
        return await p.button(args[0] if args else "home")
    if cmd == "type":
        keys = _flag(args, "--keys")
        return await p.type_text(" ".join(args), keys=keys)
    if cmd == "clear":
        return await p.clear_field()
    if cmd == "key":
        return await p.key(args[0])
    if cmd == "clipboard":
        return await p.set_clipboard(" ".join(args)) if args else {"clipboard": await p.get_clipboard()}
    if cmd == "open":
        return await p.open_app(" ".join(args))
    if cmd == "apps":
        return sorted((await p.apps()).keys())
    if cmd == "url":
        return await p.open_url(args[0], args[1] if len(args) > 1 else None)
    if cmd == "shortcut":
        return await p.shortcut(args[0], " ".join(args[1:]) if len(args) > 1 else None)
    if cmd == "web-close":
        await p.web_close(); return {"web": "closed"}
    if cmd == "web":
        js = None
        if "--js" in args:
            i = args.index("--js"); js = " ".join(args[i + 1:]); args = args[:i]
        return await p.web(args[0] if args else None, js)
    if cmd == "storage":
        return await p.storage(int(args[0]) if args else 15)
    if cmd == "uninstall":
        return await p.uninstall(" ".join(args), confirm=confirm)
    if cmd == "run":
        import shlex
        results = []
        for part in [x.strip() for x in " ".join(args).split(";") if x.strip()]:
            c, *a = shlex.split(part)
            r = await dispatch(p, c, a)
            results.append({part: r})
            if isinstance(r, dict) and ({"blocked", "not_found", "error"} & r.keys()):
                break
        return results
    raise ValueError(f"unknown command {cmd!r}; try ./phone help")




# ---------------------------------------------------------------------------- service
def _live_token(p) -> Optional[int]:
    """The live Device's cancel generation now (None when there is no live stream)."""
    try:
        return p.live.token() if p is not None and p.frames else None
    except Exception:  # noqa: BLE001
        return None


LIVE_FAST = ("state", "shot", "ref", "wait-change", "still", "watch", "cancel", "help")


def tunnel_dead(e: BaseException) -> bool:
    """The service's link to the device is gone (unplugged, the tunnel closed): only a new service helps."""
    text = f"{type(e).__name__}: {e}".lower()
    return (isinstance(e, (ConnectionError, EOFError)) or "dial plane is closed" in text
            or "connectionterminated" in text or "tunnel" in text and "closed" in text)


class Plugged:
    """Which devices usbmux sees, cached for a moment (the route check asks on every routed request), and their
    classes (asked once per device)."""

    def __init__(self, ttl: float = 2.0):
        self.ttl, self.at, self.serials, self.classes = ttl, 0.0, [], {}

    async def now(self) -> Optional[list[str]]:
        """The plugged serials, or None when usbmux could not be asked: not knowing is not "unplugged" (12-20:
        unplugging one device made Apple's USB service drop every connection for a moment)."""
        if time.monotonic() - self.at > self.ttl:
            from pymobiledevice3 import usbmux
            try:
                devs = await usbmux.list_devices()
            except Exception:  # noqa: BLE001
                return None
            self.serials = list(dict.fromkeys(d.serial for d in devs))
            self.at = time.monotonic()
        return self.serials

    async def kind(self, serial: str) -> str:
        if serial not in self.classes:
            from pymobiledevice3.lockdown import create_using_usbmux
            try:
                async with await create_using_usbmux(serial=serial, autopair=False) as ld:
                    self.classes[serial] = str(ld.all_values.get("DeviceClass") or "").lower()
            except Exception:  # noqa: BLE001
                return ""
        return self.classes[serial]


async def route_refused(me: Optional[str], route: str, plugged: "Plugged") -> Optional[str]:
    """A request whose device was chosen from the registry alone: refuse it (None = fine) when the choice would be
    a guess. ROUTE 'auto': no --device; fine if this device is the only one plugged in or the `phone switch`
    default. 'iphone' / 'ipad': fine if this is the only one of that kind plugged in."""
    serials = await plugged.now()
    if serials is None:
        return "cannot ask usbmux which devices are plugged in; try again"
    if not me or not any(s.lower() == me.lower() for s in serials):
        return "this service's device is not plugged in"
    if route == "auto":
        if len(serials) > 1 and (saved_device() or "").lower() != me.lower():
            return "several devices and this one is not the default"
        return None
    if route in ("iphone", "ipad"):
        kinds = [await plugged.kind(s) for s in serials]
        hits = [s for s, k in zip(serials, kinds) if k == route]
        if len(hits) != 1 or hits[0].lower() != me.lower():
            return f"not the only {route} plugged in"
        return None
    return f"unknown route {route!r}"


async def handle_request(req: dict, holder: dict, lock: asyncio.Lock, stop: asyncio.Event) -> dict:
    """One request to the service. Order: (1) the target device is checked first, for every command but `stop`:
    a --device that does not match (or cannot be verified against) the device this service runs for is refused
    before anything is read, located, tapped or cancelled; a device chosen from the registry alone (`route`) is
    refused when that choice would be a guess. (2) a `live` request takes the live Device's cancel token on
    arrival, so a `live cancel` that comes after it drops it even while it is queued, waits for OCR or for the
    model, or is checked: its gesture is never sent. (3) reading, locating without --tap and cancel do not queue
    behind a long command; everything else runs one at a time. (4) a command that fails because the link to the
    device is dead says whether any input reached the device (`sent`), and the service stops: the client starts
    a new one and sends the command again only if nothing was sent."""
    cmd0, args0 = req.get("cmd"), req.get("args") or []
    want = req.get("device")
    p = holder.get("p")
    t0 = time.monotonic()
    wall_arrived = time.time()
    if cmd0 == "ping":
        return {"ok": True, "result": {"device": getattr(p, "udid", None) if p is not None else None,
                                       "ready": p is not None}, "secs": 0.0}
    if cmd0 != "stop" and want:
        have = (getattr(p, "udid", None) or "") if p is not None else ""
        if not have or want.lower() != have.lower():
            return {"ok": False, "wrong_device": have or None, "secs": 0.0,
                    "error": "service runs for another device (or cannot tell which); nothing was done"}
    if cmd0 != "stop" and req.get("route") and p is not None and not getattr(p, "wifi", False):
        why = await route_refused(p.udid, req["route"], holder.setdefault("plugged", Plugged()))
        if why:
            return {"ok": False, "route_refused": why, "secs": 0.0, "error": f"not sent: {why}"}
    token = _live_token(p) if cmd0 == "live" else None
    if (cmd0 == "live" and args0 and p is not None
            and (args0[0] in LIVE_FAST or (args0[0] == "locate" and "--tap" not in args0))):
        try:
            if args0[0] == "cancel":
                if p._live is not None:
                    p._live.cancel()                 # only work this service's live Device has accepted
                out = {"ok": True, "result": {"cancel": "requested"}}
            else:
                out = {"ok": True, "result": await live_command(p, args0, wall_arrived, token=token)}
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if tunnel_dead(e):
                out.update(tunnel_dead=True, sent=False)
                _stop_soon(stop)
        out["secs"] = round(time.monotonic() - t0, 3)
        return out
    async with lock:
        t0 = time.monotonic()
        sent0 = getattr(p, "sent", 0)
        try:
            if cmd0 == "stop":
                out = {"ok": True, "result": "stopping"}; stop.set()
                threading.Timer(20, lambda: os._exit(0)).start()      # watchdog: never linger
            elif p is None:
                out = {"ok": False, "error": "the service is still starting"}
            elif cmd0 == "live" and token is not None and _live_token(p) != token:
                out = {"ok": True, "result": {"error": "cancelled while queued; nothing sent", "cancelled": True,
                                              "outcome": "not_sent"}}
            else:
                p.live_arrived = wall_arrived
                p.live_token = token
                out = {"ok": True, "result": await dispatch(p, cmd0, args0)}
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            log.warning("command %s failed: %s", cmd0, out["error"])
            if tunnel_dead(e):
                # `live` gestures go over the live Device's own input path (not counted): count them as sent
                sent = getattr(p, "sent", 0) != sent0 or cmd0 == "live"
                out.update(tunnel_dead=True, sent=sent)
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} link to the device died during {cmd0} "
                      f"(sent={sent}); stopping", flush=True)
                _stop_soon(stop)
        out["secs"] = round(time.monotonic() - t0, 2)
    return out


def _stop_soon(stop: asyncio.Event):
    """Stop the service after this answer is out (its link to the device is dead)."""
    asyncio.get_running_loop().call_later(0.2, stop.set)
    threading.Timer(25, lambda: os._exit(0)).start()


async def watch_link(p, stop: asyncio.Event, every: float = 1.0, grace: float = 3.0):
    """A Wi-Fi service: once its tunnel has been closed for GRACE seconds, stop (the next `phone --wifi` command starts a
    fresh one, which lifts any finger first). 5.1: no service hangs on a dead Wi-Fi link."""
    dead_since = None
    while not stop.is_set():
        await asyncio.sleep(every)
        if p.link_alive():
            dead_since = None
            continue
        dead_since = dead_since or time.monotonic()
        if time.monotonic() - dead_since >= grace:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} the Wi-Fi link is gone; stopping", flush=True)
            stop.set()
            threading.Timer(25, lambda: os._exit(0)).start()
            return


async def watch_plugged(p, stop: asyncio.Event, plugged: "Plugged", every: float = 3.0, misses: int = 2):
    """Stop the service once its device has been missing from usbmux for MISSES checks in a row (unplugged)."""
    gone = 0
    while not stop.is_set():
        await asyncio.sleep(every)
        serials = await plugged.now()
        if p.udid and serials is not None and not any(s.lower() == p.udid.lower() for s in serials):
            gone += 1
            if gone >= misses:
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} the device is no longer plugged in; stopping", flush=True)
                stop.set()
                threading.Timer(25, lambda: os._exit(0)).start()
                return
        else:
            gone = 0


async def serve(serial: Optional[str], wifi: bool = False):
    # bind first: if another instance already owns the port, quit before touching the device
    from phone_control._server import SERVE_BASE, device_ports, registry_update
    serve_port, stream_port = device_ports(serial) if serial else (SERVE_BASE, None)
    lock = asyncio.Lock()
    stop = asyncio.Event()
    holder: dict = {}

    async def handle(reader, writer):
        try:
            req = json.loads((await reader.readline()).decode())
        except Exception:  # noqa: BLE001
            writer.close(); return
        out = await handle_request(req, holder, lock, stop)
        writer.write((json.dumps(out, ensure_ascii=False, default=str) + "\n").encode())
        try:
            await writer.drain()
        finally:
            writer.close()

    try:
        server = await asyncio.start_server(handle, "127.0.0.1", serve_port)
    except OSError:
        print("another phone service is already running", flush=True)
        return
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} starting (device={redact_ids(serial or 'auto')}, ports={serve_port}/"
          f"{stream_port}, pid={os.getpid()})", flush=True)
    try:
        n = await asyncio.to_thread(clean_old_logs)
        if n:
            print(f"moved {n} log files older than {KEEP_LOG_DAYS} days to the Recycle Bin", flush=True)
        from phone_control import cli as _live_cli
        _live_cli.cleanup_shots()            # automatic `live shot` files: newest 16, none older than 15 min
        async with Phone(serial, stream_port=stream_port, wifi=wifi) as p:
            holder["p"] = p
            p.udid = serial or (await asyncio.to_thread(list_devices) or [None])[0]
            print("timings: " + json.dumps(p.timings), flush=True)
            with open(LOG_DIR / "startup_times.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "device": p.udid,
                                    "mount_state": getattr(p, "mount_state", None), **p.timings}) + "\n")
            if serial:
                registry_update(serial, pid=os.getpid(), started=time.strftime("%Y-%m-%d %H:%M:%S"))
            print(f"ready on {serve_port}: eyes={p.eyes}{' (Wi-Fi)' if wifi else ''}", flush=True)
            # a Wi-Fi service is not in usbmux's USB list: it ends when its link dies (tunnel_dead), not by unplugging
            watcher = asyncio.ensure_future(watch_link(p, stop) if wifi else
                                            watch_plugged(p, stop, holder.setdefault("plugged", Plugged())))
            async with server:
                await stop.wait()
            watcher.cancel()
    finally:
        server.close()
        if serial:
            try:
                registry_update(serial, _if_pid=os.getpid(), pid=None)
            except Exception:  # noqa: BLE001
                pass
        try:
            from phone_control import cli as _live_cli
            _live_cli.cleanup_shots()
        except Exception:  # noqa: BLE001
            pass


