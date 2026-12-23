"""Thin client behind `phone` / `phone.cmd`: `phone live ...` goes straight to the running service using the
standard library only (started with `python -S`: no site-packages, no project imports), which saves ~0.2 s per
call. Which service: the device registry logs/run/devices.json (each device has its own port) names the
`phone switch` default if its service runs, else the only running one; that service checks the choice is not a
guess (`route`). Everything else, and every case that is not a plain answer from a running service (not started
yet, --device, no clear choice, service gone, timeout, error), runs the full phone.py exactly as before."""
import json
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT = 300                  # = phone.client_timeout("live", ...)


def target():
    """(serve port, serial) of the service a plain `live` command goes to, or None (the full client decides)."""
    state = os.environ.get("PHONE_STATE_DIR") or os.path.join(HERE, "logs", "run")
    try:
        with open(os.path.join(state, "devices.json"), encoding="utf-8") as f:
            devs = json.load(f).get("devices", {})
    except (OSError, ValueError, AttributeError):
        return None
    live = {s: e for s, e in devs.items() if e.get("pid") and e.get("serve_port")}
    try:
        with open(os.path.join(HERE, "logs", "current_device"), encoding="utf-8") as f:
            saved = f.read().strip()
    except OSError:
        saved = ""
    if saved in live:
        return live[saved]["serve_port"], saved
    if len(live) == 1:
        serial, e = next(iter(live.items()))
        return e["serve_port"], serial
    return None


def full():
    """The complete client (phone.py main), with site-packages loaded as a normal start would."""
    _phone().main()


def fast(args: list[str]) -> bool:
    """True when the service answered (the answer is printed); False when nothing was sent."""
    to = target()
    if to is None:
        return False
    try:
        s = socket.create_connection(("127.0.0.1", to[0]), timeout=0.5)
    except OSError:
        # no service: the full client starts it. On Windows a refused local connect waits the whole timeout
        # (0.5 s), so tell phone.py not to try again before starting the service
        os.environ["PHONE_SERVICE_DOWN"] = "1"
        return False
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    with s:
        s.settimeout(TIMEOUT)
        s.sendall((json.dumps({"cmd": "live", "args": args, "device": to[1], "route": "auto"}) + "\n").encode())
        data = b""
        try:
            while not data.endswith(b"\n"):
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        except TimeoutError:
            _phone().exit_still()
        except OSError:
            _phone().exit_gone()
    if not data:
        _phone().exit_gone()
    resp = json.loads(data.decode())
    if resp.get("route_refused") or resp.get("wrong_device") or resp.get("tunnel_dead") and not resp.get("sent"):
        return False                       # nothing was done: the full client picks the device (and may restart)
    result = resp.get("result") if resp.get("ok") else None
    if not resp.get("ok") or not isinstance(result, (dict, str)):
        _phone().finish(resp)              # errors (redacted) and other shapes: the full printer
        return True
    print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=1, default=str))
    print(f"[{resp.get('secs')}s]", file=sys.stderr)
    return True


def study(args: list[str]) -> int:
    """`phone study ...` (= study.cmd): study/main.py in the same .venv, UTF-8 mode, unbuffered."""
    import subprocess
    here = HERE
    if args[:1] == ["help"]:
        args = ["--help"]
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", PYTHONNOUSERSITE="1")
    env["PYTHONPATH"] = here + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        return subprocess.call([sys.executable, "-X", "utf8", "-u", os.path.join(here, "study", "main.py"), *args],
                               env=env)
    except KeyboardInterrupt:
        return 130


def _phone():
    import site
    site.main()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import phone
    return phone


def main():
    args = sys.argv[1:]
    if args[:1] == ["study"]:
        sys.exit(study(args[1:]))
    plain = (len(args) >= 2 and args[0] == "live" and "--device" not in args and not os.environ.get("PHONE_DEVICE")
             and args[1] not in ("help", "-h", "--help"))
    if plain and fast(args[1:]):
        return
    full()


if __name__ == "__main__":
    main()
