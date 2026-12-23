"""The one local stream process per device: `pymobiledevice3 ... display serve-web`.

It holds the device's screen stream (HEVC over HTTP, any number of readers) and its touch / key / button
input. Every user of this project shares it:

* attach when something already listens on the port and it is serve-web (never start a second one: serve-web
  starts a device stream session before it notices that the port is taken);
* otherwise mount the developer image if needed and start one, and note it in a small state file (process id,
  its start time, port, device): the proof that this project started it;
* on release, stop it only if that state file still matches the running process (not by PID or port alone) and
  no other process (this one included) is still connected to it. Another reader keeps it running; the last one
  out stops it, whoever started it. A serve-web started by anything else is never stopped.

Check, start and release run one at a time per port under a Windows named mutex (Server.claim()); a reader keeps
holding it until its stream connection is open, so a process releasing at that moment counts it. If a process
died in the middle of a start, the state file still names the process it started: the next one waits for that
process's port instead of starting a second one (and stops it if it never opens its port). After a start, the
process listening is checked to be the one started. The mutex is never taken per frame.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

PORT = int(os.environ.get("PHONE_STREAM_PORT", "8766"))
# test hook only: a JSON list run instead of `python -m pymobiledevice3 ... serve-web` ({port} is replaced); no
# developer-image mount then. Used by the offline checks to start a stand-in stream process.
_CMD_ENV = "PHONE_SERVE_WEB_CMD"
ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---- one pair of ports per device -------------------------------------------------------------------------
# Every device gets its own command-service port and stream port, recorded in logs/run/devices.json (under a file
# lock) so the same device keeps them. The first device gets 8765/8766 (as before); the next pairs are 8775/8776,
# 8785/8786, ... skipping ports another program holds. The file also notes the device's kind, name, its service
# process and log, read by `phone devices` and the thin client phonec.py (which reads it without a lock: it is
# always replaced whole).
SERVE_BASE = 8765
PORT_STEP = 10
KEEP_LOGS = 5               # per device: service and stream logs, newest first


def registry_file() -> Path:
    from ._xlock import state_dir
    return state_dir() / "devices.json"


def read_registry() -> dict:
    """{serial: {serve_port, stream_port, kind, name, tag, pid, started, log}}; {} when there is none."""
    try:
        data = json.loads(registry_file().read_text(encoding="utf-8"))
        return data.get("devices", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_registry(devs: dict) -> None:
    from ._xlock import atomic_write
    atomic_write(registry_file(), json.dumps({"devices": devs}, ensure_ascii=False, indent=1).encode("utf-8"))


class _RegistryLock:
    def __enter__(self):
        from ._xlock import FileLock, state_dir
        self.f = FileLock(state_dir() / "devices.lock").acquire(15)
        return self

    def __exit__(self, *exc):
        self.f.release()


def find_serial(wanted: Optional[str], devs: Optional[dict] = None) -> Optional[str]:
    """The registered serial WANTED names: the whole serial (dashes optional) or its last 4+ characters, if only
    one registered device ends with them."""
    if not wanted or len(wanted) < 4:
        return None
    devs = read_registry() if devs is None else devs
    w = wanted.lower().replace("-", "")
    hits = [s for s in devs if s.lower().replace("-", "") == w]
    if not hits:
        hits = [s for s in devs if s.lower().replace("-", "").endswith(w)]
    return hits[0] if len(hits) == 1 else None


def device_tag(serial: str, kind: Optional[str] = None) -> str:
    """A short name for file names that does not show the serial: 'iphone-3fa0'."""
    import hashlib
    return f"{kind or 'device'}-{hashlib.sha1(serial.lower().encode()).hexdigest()[:4]}"


def _port_free(port: int) -> bool:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _held_for(port: int, serial: str) -> bool:
    """PORT is held by a process of this project for SERIAL (its stream process or its phone service)."""
    import psutil
    try:
        for c in psutil.net_connections("tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
                cmd = [x.lower() for x in psutil.Process(c.pid).cmdline()]
                return serial.lower() in cmd and (_is_serve_web(cmd) or "serve" in cmd)
    except psutil.Error:
        return False
    return False


def device_ports(serial: str, kind: Optional[str] = None, name: Optional[str] = None) -> tuple[int, int]:
    """(service port, stream port) of SERIAL: the recorded pair, else the first free pair (recorded now)."""
    with _RegistryLock():
        devs = read_registry()
        e = devs.get(serial)
        if e and e.get("serve_port") and e.get("stream_port"):
            changed = False
            for k, v in (("kind", kind), ("name", name)):
                if v and e.get(k) != v:
                    e[k] = v; changed = True
            if changed:
                if kind:
                    e["tag"] = device_tag(serial, kind)
                _write_registry(devs)
            return e["serve_port"], e["stream_port"]
        used = {p for d in devs.values() for p in (d.get("serve_port"), d.get("stream_port"))}
        for k in range(200):
            sp, st = SERVE_BASE + k * PORT_STEP, SERVE_BASE + 1 + k * PORT_STEP
            if sp in used or st in used:
                continue
            if all(_port_free(p) or _held_for(p, serial) for p in (sp, st)):
                break
        else:
            raise StreamError("busy", "no free pair of local ports for the device")
        devs[serial] = {**(e or {}), "serve_port": sp, "stream_port": st, "kind": kind or (e or {}).get("kind"),
                        "name": name or (e or {}).get("name"), "tag": device_tag(serial, kind)}
        _write_registry(devs)
        return sp, st


def registry_update(serial: str, _if_pid: Optional[int] = None, **fields) -> None:
    """Change some fields of a registered device (pid=None: its service has stopped). Unknown devices are skipped;
    with _IF_PID only while the recorded service is that process (a newer one is left alone)."""
    with _RegistryLock():
        devs = read_registry()
        if serial not in devs or (_if_pid is not None and devs[serial].get("pid") != _if_pid):
            return
        devs[serial].update(fields)
        _write_registry(devs)


def stream_port(serial: Optional[str]) -> int:
    """The stream port for SERIAL (registered or allocated now); PORT when no serial is given."""
    return device_ports(serial)[1] if serial else PORT


def port_owner(port: int) -> Optional[str]:
    """The registered serial whose pair includes PORT."""
    for s, e in read_registry().items():
        if port in (e.get("serve_port"), e.get("stream_port")):
            return s
    return None


def new_log(prefix: str, serial: Optional[str], port: Optional[int] = None) -> Path:
    """A fresh timestamped log file logs/PREFIX-<device tag>-<time>.log; only the newest KEEP_LOGS of that device
    stay (older ones are deleted)."""
    d = log_path().parent
    e = read_registry().get(serial or "") or {}
    tag = e.get("tag") or (device_tag(serial, e.get("kind")) if serial else f"port{port or PORT}")
    old = sorted(d.glob(f"{prefix}-{tag}-*.log"))
    for f in old[:max(0, len(old) - KEEP_LOGS + 1)]:
        try:
            f.unlink()
        except OSError:
            pass
    now = time.time_ns()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now / 1e9)) + f"-{now // 1000 % 1_000_000:06d}"
    path = d / f"{prefix}-{tag}-{stamp}.log"
    n = 1
    while path.exists():
        n += 1
        path = d / f"{prefix}-{tag}-{stamp}_{n:02d}.log"        # '_' sorts after '.': names stay in time order
    return path


class StreamError(RuntimeError):
    """The stream could not be started or attached; `.kind` says why (busy, no_device, start_failed, ...)."""

    def __init__(self, kind: str, msg: str):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


def python_for_server() -> str:
    """The project's venv python (has the pinned pymobiledevice3) or, failing that, this interpreter."""
    # A standalone installed client must not borrow a sibling development venv.
    if (Path(sys.prefix) / ".study-owned").is_file():
        return str(Path(sys.prefix) / "Scripts" / "python.exe")
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    exe = Path(sys.executable)
    return str(exe.with_name("python.exe")) if exe.name.lower() == "pythonw.exe" else sys.executable


def log_path() -> Path:
    d = ROOT / "logs"
    if os.environ.get("PHONE_STATE_DIR"):           # the offline checks: logs next to their lock files
        d = Path(os.environ["PHONE_STATE_DIR"])
    elif not d.is_dir():
        d = Path(os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp") / "phone-control"
        d.mkdir(parents=True, exist_ok=True)
    return d / "serve-web.log"


def port_open(port: int = PORT, timeout: float = 0.3) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _is_serve_web(cmd: list[str]) -> bool:
    low = [c.lower() for c in cmd]
    return "phone_control._wireless" in low or ("serve-web" in low and "pymobiledevice3" in " ".join(low))


def find_server(port: int = PORT):
    """(listening serve-web process, its cmdline) or (None, None). Raises StreamError('busy') for another program."""
    import psutil
    for c in psutil.net_connections("tcp"):
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.pid:
            try:
                pr = psutil.Process(c.pid)
                cmd = pr.cmdline()
            except psutil.Error:
                continue
            if not _is_serve_web(cmd):
                raise StreamError("busy", f"port {port} is used by another program ({pr.name()})")
            return pr, cmd
    return None, None


def _tree_top(pr):
    """The venv launcher starts a child python: the top of the serve-web process tree."""
    import psutil
    try:
        parent = pr.parent()
        if parent is not None and _is_serve_web(parent.cmdline()):
            return parent
    except psutil.Error:
        pass
    return pr


def served_udid(cmd: list[str]) -> Optional[str]:
    low = [c.lower() for c in cmd]
    if "--udid" in low:
        i = low.index("--udid")
        return cmd[i + 1] if i + 1 < len(cmd) else None
    return None


def other_clients(port: int = PORT, exclude: Optional[set] = None) -> int:
    """Established connections to the stream port from any process except the stream process itself (this process
    counts too: another Device or reader in it may still use the stream; our own closed socket is gone already)."""
    import psutil
    exclude = set(exclude or ())
    pr, _ = find_server(port)
    if pr is not None:
        top = _tree_top(pr)
        exclude.add(top.pid)
        try:
            exclude.update(ch.pid for ch in top.children(recursive=True))
        except psutil.Error:
            pass
    n = 0
    for c in psutil.net_connections("tcp"):
        if (c.status == psutil.CONN_ESTABLISHED and c.raddr and c.raddr.port == port and c.pid
                and c.pid not in exclude):
            n += 1
    return n


def kill_tree(pid: int):
    import psutil
    try:
        parent = psutil.Process(pid)
        procs = parent.children(recursive=True) + [parent]
    except psutil.Error:
        return
    for pr in procs:
        try:
            pr.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=3)


def stop_wireless(serial: Optional[str] = None) -> int:
    """End phone_control's own Wi-Fi display readers (`python -m phone_control._wireless`) for SERIAL (every device
    when None): no wireless connection is left behind (12-20: `study stop` left one running after study had switched
    to Wi-Fi). USB streams are not touched. Returns how many were stopped."""
    import psutil
    stopped = 0
    for pr in psutil.process_iter(["cmdline"]):
        try:
            cmd = pr.info.get("cmdline") or []
            if "phone_control._wireless" not in cmd:
                continue
            udid = cmd[cmd.index("--udid") + 1] if "--udid" in cmd[:-1] else ""
            if serial and udid.lower() != serial.lower():
                continue
            top = pr
            parent = pr.parent()
            if parent is not None and "phone_control._wireless" in (parent.cmdline() or []):
                top = parent                                  # the venv launcher and its child: stop both
            if not top.is_running():
                continue
            port = int(cmd[cmd.index("--http-port") + 1]) if "--http-port" in cmd[:-1] else None
        except (psutil.Error, ValueError, IndexError):
            continue
        kill_tree(top.pid)
        stopped += 1
        st = _read_state(port) if port else None
        if st and st.get("pid") in (top.pid, pr.pid):
            _state_file(port).unlink(missing_ok=True)
    return stopped


def usb_problem(e: BaseException) -> tuple[str, str]:
    """(reason, what to do) for a failure to reach the device over USB (pymobiledevice3 exception names)."""
    name = type(e).__name__
    if name in ("NoDeviceConnectedError", "IRecvNoDeviceConnectedError", "DeviceNotFoundError"):
        return "no_device", "no iPad / iPhone found over USB: plug it in and unlock it (check with: phone devices)"
    if "Pair" in name:
        return "not_paired", (f"the device is not paired with this computer ({name}): unlock it, tap Trust and "
                              f"enter the passcode on the device, then try again")
    if name in ("ConnectionFailedToUsbmuxdError",):
        return "no_usbmux", "the Apple USB service is not running: install or start Apple Mobile Device Support"
    if "Passcode" in name or "Locked" in name:
        return "locked", f"the device is locked ({name}): unlock it and try again"
    return "no_device", f"cannot reach the device over USB ({name}); check the cable and: phone devices"


def mount_if_needed(serial: Optional[str]) -> str:
    """The developer disk image must be mounted for the display service (after each device reboot)."""
    import asyncio
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService

    async def check():
        lockdown = await create_using_usbmux(serial=serial)
        async with MobileImageMounterService(lockdown=lockdown) as m:
            return bool(await m.copy_devices())
    try:
        if asyncio.run(check()):
            return "already mounted"
    except Exception as e:  # noqa: BLE001
        raise StreamError(*usb_problem(e)) from None
    p = subprocess.run([python_for_server(), "-m", "pymobiledevice3", "mounter", "auto-mount"]
                       + (["--udid", serial] if serial else []), capture_output=True, text=True,
                       creationflags=NO_WINDOW, timeout=120)
    if p.returncode != 0:
        raise StreamError("mount_failed", "could not mount the developer disk image")
    return "mounted"


def _state_file(port: int) -> Path:
    from ._xlock import state_dir
    return state_dir() / f"serve-web-{port}.json"


def _read_state(port: int) -> Optional[dict]:
    try:
        return json.loads(_state_file(port).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _matches(state: Optional[dict], pr) -> bool:
    """The running process PR is the one this project started (same PID and the same start time)."""
    import psutil
    if not state or pr is None:
        return False
    try:
        return pr.pid == state.get("pid") and abs(pr.create_time() - state.get("create_time", -1)) < 0.01
    except psutil.Error:
        return False


class Server:
    """A handle on the shared serve-web: `owned` when this process started it."""

    def __init__(self, serial: Optional[str] = None, port: Optional[int] = None, *, wireless=False, roaming=False):
        self.roaming = roaming
        self.wireless = wireless
        self.serial, self.port = serial, (port if port is not None else stream_port(serial))
        self.log_file: Optional[Path] = None
        self.proc: Optional[subprocess.Popen] = None
        self.owned = False
        self.attached_pid: Optional[int] = None
        self.last_claim_abandoned = False

    def claim(self):
        """The cross-process lock for checking / starting / releasing this port's stream process."""
        from ._xlock import NamedMutex
        server = self

        from ._xlock import FileLock, state_dir

        class _Claim:
            # the named mutex, and a file lock in the project's logs/run: programs started from an app container
            # (own object namespace) still exclude each other through the file, which the OS frees if its holder dies
            def __enter__(self_):
                self_.m = NamedMutex(f"phone-control-serve-web-{server.port}")
                server.last_claim_abandoned = self_.m.acquire(timeout=120)
                self_.f = FileLock(state_dir() / f"serve-web-{server.port}.lock")
                try:
                    self_.f.acquire(120)
                except BaseException:
                    self_.m.release()
                    raise
                return self_

            def __exit__(self_, *exc):
                try:
                    self_.f.release()
                finally:
                    self_.m.release()
        return _Claim()

    def _command(self) -> tuple[list[str], bool]:
        if self.wireless:
            if not self.serial:
                raise StreamError("device", "wireless requires a selected paired device")
            return ([python_for_server(), "-m", "phone_control._wireless", "--http-port",
                     str(self.port), "--udid", self.serial] + (["--auto"] if self.roaming else []), False)
        test = os.environ.get(_CMD_ENV)
        if test:
            return [c.replace("{port}", str(self.port)) for c in json.loads(test)], False
        return ([python_for_server(), "-m", "pymobiledevice3", "developer", "core-device", "display", "serve-web",
                 "--http-port", str(self.port), "--no-audio"] + (["--udid", self.serial] if self.serial else []), True)

    def _wait_for_recorded_starter(self, timeout: float) -> Optional[str]:
        """A stream process recorded in the state file is alive but not listening yet: a start (maybe by a process
        that died while starting) is under way. Wait for its port instead of starting a second one. If it never
        opens its port it is ours (the record matches), so it is stopped before a new start. (A Windows named
        mutex disappears with its last holder, so 'the previous owner died' cannot be told by the mutex alone.)"""
        import psutil
        st = _read_state(self.port)
        if not st:
            return None
        try:
            pr = psutil.Process(st["pid"])
            alive = _matches(st, pr) and pr.is_running()
        except (psutil.Error, KeyError):
            alive = False
        if not alive:
            _state_file(self.port).unlink(missing_ok=True)        # a record of a process that is gone
            return None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if port_open(self.port):
                return "waited"
            if not pr.is_running():
                _state_file(self.port).unlink(missing_ok=True)
                return None
            time.sleep(0.2)
        kill_tree(pr.pid)
        _state_file(self.port).unlink(missing_ok=True)
        return "stopped a stuck start"

    def _listener_is_ours(self) -> bool:
        import psutil
        try:
            pr, _ = find_server(self.port)
        except StreamError:
            return False
        if pr is None or self.proc is None:
            return False
        try:
            top = _tree_top(pr)
            return top.pid == self.proc.pid or self.proc.pid in {p.pid for p in pr.parents()}
        except psutil.Error:
            return False

    def ensure(self, timeout: float = 30, launch: bool = True) -> str:
        """'attached' or 'launched'. Waits until the HTTP port answers. Call inside claim() (Stream.start does)."""
        if not port_open(self.port):
            self._wait_for_recorded_starter(timeout)
        pr, cmd = find_server(self.port)
        if pr is not None:
            # Same device: share it, whoever started it and whether USB or wireless.
            udid = served_udid(cmd)
            if self.serial and udid and udid.lower() != self.serial.lower():
                raise StreamError("busy", "the stream port serves another device")
            self.attached_pid = _tree_top(pr).pid
            return "attached"
        if not launch:
            raise StreamError("not_running", "no stream is running and launching was not allowed")
        if self.proc is None or self.proc.poll() is not None:
            cmdline, real = self._command()
            if real:
                mount_if_needed(self.serial)
            self.log_file = None if self.wireless else new_log("serve-web", self.serial, self.port)
            with open(self.log_file or os.devnull, "w") as log:
                self.proc = subprocess.Popen(cmdline, stdout=log, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            self.owned = True
            try:
                import psutil
                ct = psutil.Process(self.proc.pid).create_time()
            except Exception:  # noqa: BLE001
                ct = None
            from ._xlock import atomic_write
            atomic_write(_state_file(self.port), json.dumps(
                {"pid": self.proc.pid, "create_time": ct, "port": self.port, "serial_set": bool(self.serial),
                 "by": os.getpid(), "at": time.time()}).encode())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if port_open(self.port):
                if self._listener_is_ours():
                    return "launched"
                # somebody else's stream process got the port first: use it, and stop ours (it cannot bind)
                kill_tree(self.proc.pid)
                self.owned, self.proc = False, None
                _state_file(self.port).unlink(missing_ok=True)
                pr, _ = find_server(self.port)
                self.attached_pid = _tree_top(pr).pid if pr is not None else None
                return "attached"
            if self.proc.poll() is not None:
                if port_open(self.port):          # somebody else won the race: use theirs
                    self.owned, self.proc = False, None
                    return "attached"
                _state_file(self.port).unlink(missing_ok=True)
                raise StreamError("start_failed", "the stream process exited (device locked, camera in use, or "
                                                  "unplugged?)")
            time.sleep(0.2)
        raise StreamError("start_failed", "the stream process did not open its port in time")

    def release(self, count_self: bool = True) -> str:
        """Stop the stream process if this project started it (state file matches the running process) and nobody
        else reads it. Returns what happened."""
        with self.claim():
            return self._release(count_self)

    def _release(self, count_self: bool = True) -> str:
        try:
            pr, cmd = find_server(self.port)
        except StreamError:
            return "left running (the port belongs to another program)"
        if pr is None:
            if self.proc is not None and self.proc.poll() is None and _matches(_read_state(self.port), self.proc_ps()):
                kill_tree(self.proc.pid)
                _state_file(self.port).unlink(missing_ok=True)
                return "stopped (not listening)"
            return "gone"
        top = _tree_top(pr)
        state = _read_state(self.port)
        if not _matches(state, top):
            return "left running (not started by phone_control)"
        if other_clients(self.port, exclude=None if count_self else {os.getpid()}) > 0:
            return "left running (another reader is connected)"
        kill_tree(top.pid)
        _state_file(self.port).unlink(missing_ok=True)
        return "stopped"

    def proc_ps(self):
        import psutil
        try:
            return psutil.Process(self.proc.pid) if self.proc is not None else None
        except psutil.Error:
            return None
