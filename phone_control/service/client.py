"""Client side: devices (list, class, pick, switch, the table), each device's background service (start, stop, send,
recover), housekeeping and printing.

Every device has its own service on its own port (phone_control._server.device_ports, logs/run/devices.json).
Which device a command goes to: --device iphone|ipad|SERIAL; else the only device plugged in; else the one
`phone switch` chose. Never a guess. When the registry already tells (that device's service runs), no USB query
is made: the service itself checks the choice (`route`) and refuses when it would be a guess."""
from __future__ import annotations

from .base import *  # noqa: F401,F403
from .._server import (device_ports, find_serial, new_log, read_registry, registry_update,  # noqa: F401
                       SERVE_BASE)


# ---------------------------------------------------------------------------- housekeeping
def recycle(paths) -> int:
    """Move files to the Recycle Bin (never a permanent delete). Returns how many were moved."""
    paths = [str(Path(x).resolve()) for x in paths if Path(x).exists()]
    if not paths:
        return 0
    if os.name != "nt":                       # other systems: a trash folder inside logs/
        trash = LOG_DIR / ".trash"; trash.mkdir(exist_ok=True)
        for x in paths:
            os.replace(x, trash / Path(x).name)
        return len(paths)
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                    ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_void_p)]
    buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, ctypes.addressof(buf), None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
    return len(paths) if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 else 0


def clean_old_logs(days: float = KEEP_LOG_DAYS) -> int:
    """Logs older than DAYS go to the Recycle Bin; a big actions.log is rotated first. The `phone switch` choice and
    logs/run (ports, locks) are not logs and stay."""
    act = LOG_DIR / "actions.log"
    if act.exists() and act.stat().st_size > 2_000_000:
        act.replace(LOG_DIR / f"actions_{time.strftime('%Y%m%d_%H%M%S')}.log")
    cutoff = time.time() - days * 86400
    old = [f for f in LOG_DIR.rglob("*") if f.is_file() and f.stat().st_mtime < cutoff
           and "bak" not in f.name.lower() and f.name != "current_device"
           and f.relative_to(LOG_DIR).parts[0] != "run"]
    return recycle(old)


# ---------------------------------------------------------------------------- devices
def plugged() -> list[tuple[str, str]]:
    """(serial, 'USB' | 'Network') of every device usbmux sees, USB first, each serial once."""
    from pymobiledevice3 import usbmux

    async def go():
        return await usbmux.list_devices()
    try:
        devs = asyncio.run(go())
    except Exception:  # noqa: BLE001  (usbmux / Apple Devices not running)
        return []
    out: dict[str, str] = {}
    for d in sorted(devs, key=lambda d: d.connection_type != "USB"):
        out.setdefault(d.serial, d.connection_type)
    return list(out.items())


def list_devices() -> list[str]:
    """Serial numbers (UDIDs) of the plugged-in devices, USB first."""
    return [s for s, _ in plugged()]


DEVICE_CLASSES = ("iphone", "ipad")
CURRENT_DEVICE = LOG_DIR / "current_device"       # the device `phone switch` chose last (logs/ is never in git)


def device_info(serials: Optional[list[str]] = None) -> dict[str, dict]:
    """Serial -> {"kind": "iphone" | "ipad" | "", "name": the device's own name}; empty values when it does not
    answer (locked before the first trust, or just unplugged)."""
    serials = list_devices() if serials is None else serials

    async def one(serial):
        from pymobiledevice3.lockdown import create_using_usbmux
        try:
            async with await create_using_usbmux(serial=serial, autopair=False) as ld:
                v = ld.all_values
                return {"kind": str(v.get("DeviceClass") or "").lower(), "name": str(v.get("DeviceName") or "")}
        except Exception:  # noqa: BLE001
            return {"kind": "", "name": ""}

    async def go():
        return await asyncio.gather(*(one(s) for s in serials))
    return dict(zip(serials, asyncio.run(go()))) if serials else {}


def device_classes(serials: Optional[list[str]] = None) -> dict[str, str]:
    """Serial -> device class in lower case ("iphone", "ipad", ...); "" when the device does not answer."""
    return {s: i["kind"] for s, i in device_info(serials).items()}


def saved_device() -> Optional[str]:
    try:
        return CURRENT_DEVICE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def tail(serial: Optional[str]) -> str:
    """The end of a serial, enough to tell devices apart on screen (and to pass to --device)."""
    return "…" + serial.replace("-", "")[-6:] if serial else "?"


def _same_serial(a: str, b: str) -> bool:
    return a.lower().replace("-", "") == b.lower().replace("-", "")


def pick_device(wanted: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """(serial, None) or (None, message for the user). WANTED: a serial (or its last 4+ characters), "iphone" /
    "ipad", or None (the only device plugged in, else the one `phone switch` chose last)."""
    devs = list_devices()
    if wifi_wanted() and wanted:
        s = wifi_target(wanted, devs)
        if s:
            return s, None
    if wanted and wanted.lower() in DEVICE_CLASSES:
        kind = {"iphone": "iPhone", "ipad": "iPad"}[wanted.lower()]
        classes = device_classes(devs) if devs else {}
        hit = [d for d in devs if classes.get(d) == wanted.lower()]
        if len(hit) == 1:
            return hit[0], None
        if not hit:
            now = ", ".join((classes.get(d) or "?") + " " + tail(d) for d in devs) or "没有"
            return None, f"没找到插着的 {kind}：插上数据线并解锁。现在插着的：{now} / no {kind} found"
        return None, (f"插着 {len(hit)} 台 {kind}，请用 --device 序列号末几位 选一台：{', '.join(map(tail, hit))}"
                      f" / several {kind}s: add --device SERIAL")
    if wanted:
        hit = [d for d in devs if _same_serial(d, wanted)]
        if not hit and len(wanted.replace("-", "")) >= 4:
            hit = [d for d in devs if d.lower().replace("-", "").endswith(wanted.lower().replace("-", ""))]
        if len(hit) == 1:
            return hit[0], None
        return None, (f"找不到这台设备：{tail(wanted)}。现在插着的：{', '.join(map(tail, devs)) or '没有'}"
                      f" / device not found")
    if not devs:
        return None, ("没找到插着的 iPad / iPhone：插上数据线、解锁，第一次要在设备上点「信任」。"
                      "可以跑 `phone doctor` 逐项检查。 / no device found")
    if len(devs) > 1:
        saved = saved_device()
        if saved in devs:
            return saved, None
        return None, (f"插着 {len(devs)} 台设备，请加 --device iphone 或 --device ipad（也可以写序列号末几位）选一台，"
                      f"或者先跑 `phone switch iphone|ipad`：{', '.join(map(tail, devs))}"
                      f" / several devices: add --device iphone|ipad|SERIAL, or run `phone switch`")
    return devs[0], None


def register(serial: str) -> tuple[int, int]:
    """SERIAL's ports (allocated on its first use), with its kind and name noted once."""
    e = read_registry().get(serial) or {}
    if not e.get("kind"):
        info = device_info([serial]).get(serial) or {}
        return device_ports(serial, info.get("kind") or None, info.get("name") or None)
    return device_ports(serial)


def service_alive(serial: str) -> bool:
    """SERIAL's service answers on its port."""
    e = read_registry().get(serial) or {}
    if not e.get("serve_port"):
        return False
    try:
        return _send("ping", [], timeout=5, port=e["serve_port"]) is not None
    except (ServiceGone, StillRunning, ValueError):
        return False


def switch_device(target: Optional[str]) -> dict:
    """Make TARGET (iphone / ipad / serial) the default for commands without --device. No service is stopped or
    started: each device keeps its own."""
    if not target:
        devs = plugged()
        classes = device_classes([s for s, _ in devs]) if devs else {}
        return {"plugged_in": [{"device": classes.get(d) or "?", "serial": tail(d), "via": via} for d, via in devs],
                "default": tail(saved_device()) if saved_device() else None, "usage": "phone switch iphone|ipad"}
    serial, msg = pick_device(target)
    if msg:
        print("ERROR:", msg); sys.exit(2)
    CURRENT_DEVICE.write_text(serial, encoding="utf-8")
    register(serial)
    e = read_registry().get(serial) or {}
    return {"default_now": e.get("kind") or "?", "serial": tail(serial),
            "service": "running" if service_alive(serial) else "starts with the first command",
            "ports": [e.get("serve_port"), e.get("stream_port")]}


# ---------------------------------------------------------------------------- talking to a device's service
class ServiceGone(Exception):
    pass


class StillRunning(Exception):
    """The client stopped waiting; the service may still be working on the command."""


def client_timeout(cmd: str, args: list[str]) -> float:
    """How long the client waits for an answer: long checked commands get their own limit plus a margin."""
    return 300


READ_ONLY = {"status", "screen", "state", "wait-name", "look", "shot", "elements", "apps", "storage", "wait", "ping"}
LIVE_READ = {"state", "shot", "ref", "wait-change", "still", "watch", "help"}


def read_only(cmd: str, args: list[str]) -> bool:
    """Commands that change nothing on the device: sent again after the service was lost in the middle."""
    if cmd == "live":
        return bool(args) and (args[0] in LIVE_READ or (args[0] == "locate" and "--tap" not in args))
    if cmd == "clipboard":
        return not args
    return cmd in READ_ONLY


def _send(cmd: str, args: list[str], timeout: float = 300, device: Optional[str] = None,
          port: Optional[int] = None, route: Optional[str] = None) -> Optional[dict]:
    """One request to the service on PORT (default: DEVICE's registered port). None = no service listening.
    Raises ServiceGone if it accepted the command and then disappeared. ROUTE ('auto', 'iphone', 'ipad'): the
    device was chosen from the registry alone; the service checks that the choice is not a guess."""
    if port is None:
        e = read_registry().get(device or "") or {}
        port = e.get("serve_port")
        if port is None:
            return None
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
    except OSError:
        return None
    with s:
        s.settimeout(timeout)
        req = {"cmd": cmd, "args": args, "device": device}
        if route:
            req["route"] = route
        s.sendall((json.dumps(req) + "\n").encode())
        data = b""
        try:
            while not data.endswith(b"\n"):
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        except TimeoutError as e:                    # no answer yet: not proof that the service is gone
            raise StillRunning(str(e)) from e
        except OSError as e:
            raise ServiceGone(str(e)) from e
        if not data:
            raise ServiceGone("connection closed")
        return json.loads(data.decode())


def quick_target(wanted: Optional[str]) -> Optional[tuple[str, Optional[str]]]:
    """(serial, route) from the registry alone (no USB query), when the device's service runs; else None."""
    devs = read_registry()
    live = {s: e for s, e in devs.items() if e.get("pid")}
    if wanted:
        s = find_serial(wanted, devs)
        if s:
            return s, None
        if wanted.lower() in DEVICE_CLASSES:
            hits = [s for s, e in live.items() if e.get("kind") == wanted.lower()]
            if len(hits) == 1:
                return hits[0], wanted.lower()
        return None
    saved = saved_device()
    if saved in live:
        return saved, "auto"
    if len(live) == 1:
        return next(iter(live)), "auto"
    return None


def call(cmd: str, args: list[str], device: Optional[str] = None, timeout: Optional[float] = None) -> dict:
    """Send one command to the right device's service, starting that service if needed. If its tunnel died (the
    device was unplugged and plugged back, say) or the service vanished, it is restarted and the command sent
    once more, but only when nothing of it had reached the device. Returns the service's answer, or
    {"ok": False, "error": ..., "fatal": True} when there is no device to send it to or the service does not
    start. Raises StillRunning (no answer in time), ServiceGone (lost after the command may have done something)."""
    timeout = timeout or client_timeout(cmd, args)
    down = os.environ.pop("PHONE_SERVICE_DOWN", None) == "1"   # phonec.py has just found no service listening
    resp, serial = None, None
    q = None if down else quick_target(device)
    if q:
        try:
            resp = _send(cmd, args, timeout, device=q[0], route=q[1])
        except ServiceGone:
            if not read_only(cmd, args):
                raise
            resp = None
        if resp is not None and (resp.get("wrong_device") or resp.get("route_refused")):
            resp = None                              # the registry's guess does not hold: ask USB below
        elif resp is not None:
            serial = q[0]
    if resp is None:
        serial, msg = pick_device(device)
        if msg:
            return {"ok": False, "error": msg, "fatal": True}
        register(serial)
        resp = _attempt(serial, cmd, args, timeout)
        if isinstance(resp, dict) and resp.get("fatal"):
            return resp
    if resp and dead_link(resp, cmd, args):
        if resp.get("sent"):
            resp["error"] = (str(resp.get("error")) + " | 和设备的连接断了，这条命令可能做了一半，没有重做；先 `phone status` "
                             "看看画面。下一条命令会自动重连 / the device link died mid-command; not repeated")
            return resp
        print("和设备的连接断了，重开这台设备的后台程序再做一次… / device link died; restarting its service",
              file=sys.stderr)
        _stop_service(serial)
        resp = _attempt(serial, cmd, args, timeout)
    return resp or {"ok": False, "error": "no response", "fatal": True}


def dead_link(resp: dict, cmd: str, args: list[str]) -> bool:
    """The service says its link to the device died. A service of an older version does not say so (no
    tunnel_dead / sent): its error text is taken for it, but only for a read-only command, which is safe to redo."""
    if resp.get("tunnel_dead"):
        return True
    if resp.get("ok", True) or "sent" in resp or not read_only(cmd, args):
        return False
    err = str(resp.get("error") or "").lower()
    return "dial plane is closed" in err or "connectionterminated" in err or err.startswith("connectionerror")


def _attempt(serial: str, cmd: str, args: list[str], timeout: float, again: bool = True) -> Optional[dict]:
    """Send to SERIAL's service; start it when nothing listens (or another device's service holds the port)."""
    try:
        resp = _send(cmd, args, timeout, device=serial)
    except ServiceGone:
        if not (again and read_only(cmd, args)):
            raise
        _stop_service(serial)
        resp = None
    if resp is not None and resp.get("wrong_device"):
        _stop_port(read_registry()[serial]["serve_port"])          # an older service for another device
        resp = None
    if resp is None:
        if not ensure_service(serial):
            return {"ok": False, "error": service_failed(serial), "fatal": True}
        resp = _send(cmd, args, timeout, device=serial)
    return resp


def _cleanup_leftovers(serial: Optional[str] = None) -> int:
    """Kill SERIAL's own `phone.py serve` processes (None: those an older version started without --device).
    Nothing else is touched."""
    pids = service_pids(serial) if serial else service_pids(legacy=True)
    for pid in pids:
        kill_tree(pid)
    return len(pids)


def _stop_port(port: int) -> int:
    """Kill a `phone.py serve` process listening on PORT (it did not answer for the device it should)."""
    import psutil
    me, n = str(ROOT / "phone.py").lower(), 0
    for c in psutil.net_connections("tcp"):
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
            try:
                cmd = [x.lower() for x in psutil.Process(c.pid).cmdline()]
            except psutil.Error:
                continue
            if "serve" in cmd and me in cmd:
                kill_tree(c.pid); n += 1
    return n


def _stop_service(serial: Optional[str]) -> dict:
    """Stop SERIAL's service (its stream process too, unless another reader still uses it). Others keep running."""
    if not serial:
        return {"stopped": "not running", "left_running": 0}
    e = read_registry().get(serial) or {}
    resp = None
    if e.get("serve_port"):
        try:
            resp = _send("stop", [], timeout=10, device=serial, port=e["serve_port"])
        except (ServiceGone, StillRunning):
            resp = None
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and service_pids(serial):
        time.sleep(0.5)
    forced = _cleanup_leftovers(serial)
    registry_update(serial, pid=None)
    return {"device": e.get("kind") or "?", "serial": tail(serial),
            "stopped": "not running" if resp is None and not forced else ("forced" if forced else "clean"),
            "left_running": len(service_pids(serial))}


def stop_services(device: Optional[str] = None, everything: bool = False) -> Any:
    """`phone stop`: the default device's service; --device X: that one; --all: every one (and leftovers)."""
    if everything:
        out = [_stop_service(s) for s, e in read_registry().items() if e.get("pid") or service_pids(s)]
        legacy = _cleanup_leftovers(None)
        rest = service_pids()                  # any other `phone.py serve` of ours (started before the registry)
        for pid in rest:
            kill_tree(pid)
        return {"stopped": out or "nothing was running", "old_services_ended": legacy + len(rest)}
    q = quick_target(device)
    serial = q[0] if q else None
    if serial is None:
        if not device and not any(e.get("pid") for e in read_registry().values()):
            legacy = _cleanup_leftovers(None)
            return {"stopped": "not running" if not legacy else f"ended {legacy} old service process(es)"}
        serial, msg = pick_device(device)
        if msg:
            return {"error": msg + "（全部停掉用 `phone stop --all` / everything: phone stop --all）"}
    return _stop_service(serial)


def wifi_wanted() -> bool:
    """`phone --wifi ...`: control over the paired Wi-Fi route (only when asked; a plugged device stays on USB)."""
    return os.environ.get("PHONE_WIFI") == "1"


def wifi_target(wanted: str, plugged: list[str]) -> Optional[str]:
    """A device the registry knows (it was plugged in here before) that is not plugged in now: its serial."""
    devs = read_registry()
    s = find_serial(wanted, devs)
    if not s and wanted.lower() in DEVICE_CLASSES:
        hits = [k for k, e in devs.items() if e.get("kind") == wanted.lower()]
        s = hits[0] if len(hits) == 1 else None
    if s and not any(_same_serial(s, d) for d in plugged):
        return s
    return None


def _start_service(serial: str) -> bool:
    serve_port, _ = register(serial)
    _cleanup_leftovers(serial)
    _stop_port(serve_port)
    log_file = new_log("service", serial)
    registry_update(serial, log=str(log_file), pid=None)
    log_file.write_text("", encoding="utf-8")
    flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    wifi = ["--wifi"] if wifi_wanted() and not any(_same_serial(serial, d) for d in list_devices()) else []
    subprocess.Popen([PYW, str(ROOT / "phone.py"), "serve", "--device", serial, "--log", str(log_file)] + wifi,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, cwd=ROOT, close_fds=True)
    t0 = time.monotonic()
    gone_since = None
    while time.monotonic() - t0 < 90:
        text = log_file.read_text(encoding="utf-8", errors="replace")
        if "ready on" in text:
            return True
        if "another phone service is already running" in text:
            return _send("ping", [], port=serve_port) is not None
        alive = bool(service_pids(serial))
        if not alive:
            gone_since = gone_since or time.monotonic()
            if time.monotonic() - gone_since > 3:   # the service died without saying ready
                return False
        else:
            gone_since = None
        time.sleep(0.3)
    return False


def _log_of(serial: str) -> Optional[Path]:
    p = (read_registry().get(serial) or {}).get("log")
    return Path(p) if p else None


def ensure_service(serial: str) -> bool:
    """Start SERIAL's service (a second try after a failure). Other devices' services are not touched."""
    kind = (read_registry().get(serial) or {}).get("kind") or "device"
    print(f"starting the {kind} service (~5-15 s)...", file=sys.stderr)
    for attempt in (1, 2):
        if _start_service(serial):
            return True
        _cleanup_leftovers(serial)
        if attempt == 1:
            lf = _log_of(serial)
            print(f"the service did not start (log: {lf.name if lf else '?'}); trying once more...", file=sys.stderr)
    return False


def service_failed(serial: str) -> str:
    lf = _log_of(serial)
    text = lf.read_text(encoding="utf-8", errors="replace")[-1500:] if lf and lf.exists() else ""
    return ("the phone service did not start. Last log lines:\n" + redact_ids(text) +
            "\nTry: unlock the device, re-plug the cable, run `phone doctor`.")


def _ensure_service(serial: Optional[str]) -> None:
    """Start the service or exit with its log (the old interface: doctor, selftest)."""
    if serial is None:
        serial, msg = pick_device(None)
        if msg:
            print("ERROR:", msg); sys.exit(2)
    register(serial)
    if not ensure_service(serial):
        print("ERROR: " + service_failed(serial)); sys.exit(1)


# ---------------------------------------------------------------------------- every device at a glance
def devices_table() -> list[str]:
    """`phone devices` / `phone status --all`: one line per device (plugged in or known from earlier): kind, name,
    end of serial, USB or wireless, locked, service, live picture or screenshots (why), running job."""
    devs = plugged()
    info = device_info([s for s, _ in devs]) if devs else {}
    reg = read_registry()
    try:
        from phone_control import jobs
        running = jobs.running()
    except Exception:  # noqa: BLE001
        running = []
    saved = saved_device()
    rows = []
    for serial, via in devs + [(s, None) for s in reg if s not in dict(devs)]:
        e = reg.get(serial) or {}
        i = info.get(serial) or {}
        kind = {"iphone": "iPhone", "ipad": "iPad"}.get(i.get("kind") or e.get("kind") or "", "设备")
        name = i.get("name") or e.get("name") or ""
        parts = [("* " if serial == saved else "  ") + kind + (f"「{name}」" if name else ""), tail(serial)]
        if via is None:
            parts.append("已断开 / unplugged")
        else:
            parts.append("USB" if via == "USB" else "无线 / wireless")
        st = None
        if e.get("serve_port"):
            try:
                st = _send("status", [], timeout=20, device=serial, port=e["serve_port"])
            except (ServiceGone, StillRunning):
                st = None
        if st and st.get("ok") and isinstance(st.get("result"), dict):
            r = st["result"]
            locked = r.get("locked")
            parts.append("锁屏 / locked" if locked else ("未锁 / unlocked" if locked is False else "锁屏? / lock ?"))
            parts.append(f"服务开 {e['serve_port']}/{e['stream_port']}")
            eyes = str(r.get("eyes") or "")
            parts.append("画面 实时 / live" if eyes == "live stream" else
                         "画面 截图 / screenshots" + (eyes[len("screenshots"):] if eyes.startswith("screenshots") else ""))
        elif st is not None:
            parts.append(f"服务出错 / service error: {redact_ids(str(st.get('error')))[:80]}")
        else:
            parts.append("服务没开 / service off")
        jobs_here = [j["kind"] for j in running if j.get("serial") and _same_serial(j["serial"], serial)]
        if jobs_here:
            parts.append("任务 / job: " + ", ".join(jobs_here))
        rows.append(" · ".join(parts))
    if not rows:
        rows.append("没有插着的设备，也没有记录 / no device")
    if any(r.startswith("* ") for r in rows):
        rows.append("（* = `phone switch` 选的默认设备 / default）")
    return rows


# ---------------------------------------------------------------------------- printing
def _print(result: Any):
    if isinstance(result, list) and result and isinstance(result[0], dict) and "text" in result[0]:
        for it in result:
            print(f"({it['x']:.3f},{it['y']:.3f}) {it['text']}")
    elif isinstance(result, str):
        print(result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str))


def exit_gone():
    print("ERROR: 后台程序在执行这条命令时退出了（设备断开了，或者程序崩了）。这条命令可能只做了一半："
          "先跑 `phone status` 看看现在的画面，再决定要不要重做。日志：logs/service-*.log\n"
          "The phone service stopped in the middle of this command (device unplugged or crash).")
    sys.exit(3)


def exit_still():
    print("ERROR: 等待结果超时，命令可能仍在后台执行。不要重做：稍后用 `phone status`（盘点用 `phone inventory status`）"
          "查看结果。\n"
          "No answer in time; the command may still be running in the service. Do not repeat it: check status later.")
    sys.exit(4)


def finish(resp: Optional[dict]):
    """Print the service's answer (shared with the thin client phonec.py)."""
    if not resp or not resp.get("ok"):
        print("ERROR:", redact_ids(str((resp or {}).get("error", "no response")))); sys.exit(1)
    _print(resp["result"])
    print(f"[{resp.get('secs')}s]", file=sys.stderr)
