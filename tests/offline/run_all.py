"""The offline acceptance check: no device, no model key, no outside request. Exit code 0 only if all pass.

    phone check                 (same as: .venv\\Scripts\\python.exe tests\\offline\\run_all.py)
    phone check -q              less output

Covers: the live frame interface phone_control (frames and coordinates in every rotation, the stream parser on a
real HEVC bitstream, freshness, still / stalled states, gestures sent once, stale-frame refusals, cancel, the
optional vision locate with its budget; test_live), region subscriptions with their fixed delivery rules
(test_watch), who starts and stops the shared stream process across processes (test_server), the service's
device check, cancel from arrival and cross-process input lock (test_service), the cost ledger across processes
(test_budget), the one DeepSeek client (test_deepseek), per-request shot files and references (test_shots), the
scroll judgement (test_motion), the reading / locating / tapping engine and its refusals (test_ui), the read-only
inventory with resume (test_inventory + `inventory demo`), background jobs (test_jobs), the DeepSeek task-card
agent with the 12/19 replays (test_agent), the PC-side checks (test_verify), and that every module compiles.
`phone test` runs this, study's tests and the study video replay.
Guards for the whole run: DEEPSEEK_API_KEY is removed and PHONE_OFFLINE=1 (the client then has no key), and
any network connection other than to this machine raises.
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODULES = ["phone.py", "phone_control/axloc.py", "phone_control/backup.py", "phone_control/doctor.py",
           "phone_control/selftest.py", "phone_control/method.py", "phone_control/skills.py", "phone_control/release.py", "phone_control/_wireless.py", "phone_control/__init__.py",
           "phone_control/_server.py", "phone_control/frame.py", "phone_control/stream.py", "phone_control/device.py",
           "phone_control/cli.py", "phone_control/vision.py", "phone_control/hid.py", "phone_control/watch.py",
           "phone_control/_xlock.py", "phone_control/budget.py", "phone_control/safety.py", "phone_control/motion.py",
           "phone_control/still.py", "phone_control/ocr.py", "phone_control/deepseek.py", "phone_control/jobs.py",
           "phone_control/toast.py", "phone_control/agent.py", "phone_control/verify.py", *[f"phone_control/service/{m}.py" for m in
           ("__init__", "base", "connect", "eyes", "touch", "keys", "apps", "commands", "client")],
           "phonec.py", "tests/offline/fake_serve_web.py",
           "examples/watch_region.py", "examples/control_readback.py", "examples/first_crop.py"]


OPTIONAL = {"phone_control/release.py"}


def guard_network():
    real = socket.socket.connect

    def connect(self, addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("offline check: outside connection blocked")
        return real(self, addr)
    socket.socket.connect = connect


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    quiet = "-q" in argv
    os.environ.pop("DEEPSEEK_API_KEY", None)
    os.environ["PHONE_OFFLINE"] = "1"
    import tempfile
    state = tempfile.TemporaryDirectory(prefix="phone-check-")
    os.environ["PHONE_STATE_DIR"] = state.name          # lock / state files of the run: never the user's
    guard_network()
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(HERE))
    t0 = time.monotonic()
    res: dict = {}

    # 1. every module compiles
    bad = []
    for m in MODULES:
        if m in OPTIONAL and not (ROOT / m).exists():
            continue                                    # private-only tools are not in the public copy
        try:
            compile((ROOT / m).read_text(encoding="utf-8"), m, "exec")      # syntax only; writes nothing
        except (SyntaxError, ValueError, OSError):
            bad.append(m)
    res["compile"] = {"ok": not bad, "failed": bad}

    # 2. the unit tests
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py", top_level_dir=str(HERE))
    stream = io.StringIO()
    r = unittest.TextTestRunner(stream=stream, verbosity=1 if quiet else 2).run(suite)
    res["tests"] = {"ok": r.wasSuccessful(), "ran": r.testsRun, "failures": len(r.failures), "errors": len(r.errors),
                    "skipped": len(r.skipped)}
    if not r.wasSuccessful() or not quiet:
        print(stream.getvalue())

    ok = all(v.get("ok") for v in res.values())
    res["ok"], res["secs"] = ok, round(time.monotonic() - t0, 1)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
