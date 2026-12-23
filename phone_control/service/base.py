"""Constants and small helpers shared by the phone service modules (paths, ports, rotation, ids)."""
from __future__ import annotations

import io
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional



class _LazyAsyncio:
    """`asyncio` costs ~0.25 s to import on Windows; the thin client (every CLI call) never needs it."""

    def __getattr__(self, name):
        import asyncio as _asyncio
        globals()["asyncio"] = _asyncio
        return getattr(_asyncio, name)


asyncio = _LazyAsyncio()
ROOT = Path(__file__).resolve().parents[2]       # the project folder (phone.py, logs/)
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
TMP_DIR = Path(os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp") / "phone-control"
_EXE = Path(sys.executable)
# console python for helper subprocesses (always started with CREATE_NO_WINDOW) and the windowless one for the service
PY = str(_EXE.with_name("python.exe")) if _EXE.name.lower() == "pythonw.exe" else sys.executable
PYW = str(_EXE.with_name("pythonw.exe")) if _EXE.with_name("pythonw.exe").exists() else PY
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
KEEP_LOG_DAYS = 7
# Each device has its own pair of ports (command service, serve-web stream): phone_control._server.device_ports,
# recorded in logs/run/devices.json. The first device gets 8765 / 8766.

logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
log = logging.getLogger("phone")

# Words that mean "this tap may delete, pay, send or uninstall" -> ask the user first (shared with phone_control).
from ..safety import DANGER_WORDS, is_dangerous  # noqa: E402,F401

ICON_MISREADS = set("到口门囗日目白回")     # what OCR makes of a folder / file icon right before a name

# Native-orientation mapping. rot270 verified on iPad Air M2 (2026-12-16); others derived by symmetry.
_TO_NATIVE = {"rot0": lambda x, y: (x, y), "rot270": lambda x, y: (1 - y, x),
              "rot90": lambda x, y: (y, 1 - x), "rot180": lambda x, y: (1 - x, 1 - y)}
_PIL_ROTATE = {"rot0": 0, "rot270": 90, "rot90": 270, "rot180": 180}

_CJK = r"[⺀-鿿　-〿＀-￯]"


def _norm(text: str) -> str:
    """Remove spaces between CJK characters (some OCR output and typed names have them)."""
    return re.sub(rf"(?<={_CJK})\s+(?={_CJK})", "", text).strip()


def _word_x(item: dict, word: str) -> float:
    """x of `word` inside an OCR line that holds more than it ("相簿是值" -> the "相簿" part),
    so tap-text hits the word, not the middle of the line. Spreads the box width evenly per character."""
    line, w = _norm(word), item.get("w") or 0
    i = item["text"].find(line) if line else -1
    if i < 0 or len(item["text"]) <= len(line) or not w:
        return item["x"]
    n = len(item["text"])
    return item["x"] - w / 2 + w * (i + len(line) / 2) / n


def kill_tree(pid: int):
    """Kill a process and everything it started (the venv python launcher starts a child python)."""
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


def service_pids(serial: Optional[str] = None, legacy: bool = False) -> list[int]:
    """PIDs of our own `phone.py serve` processes (launcher + real python), nothing else. SERIAL: only that device's;
    LEGACY: only those started without --device (by an older version)."""
    import psutil
    me, out = str(ROOT / "phone.py").lower(), []
    for pr in psutil.process_iter(["pid", "cmdline"]):
        cmd = [c.lower() for c in (pr.info.get("cmdline") or [])]
        if "serve" in cmd and me in cmd:
            if serial and serial.lower() not in cmd:
                continue
            if legacy and "--device" in cmd:
                continue
            out.append(pr.info["pid"])
    return out


_LONG_ID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}|[0-9A-Fa-f]{24,40}")


def redact_ids(text: str) -> str:
    """Device serials (UDIDs) and similar identifiers -> <id>, for anything printed to a console."""
    return _LONG_ID.sub("<id>", text)



_ROT_NAME = {0: "rot0", 90: "rot90", 180: "rot180", 270: "rot270"}
SERVICE_LOG = LOG_DIR / "service.log"     # only for a service started without --log (by hand)


def _opt(args: list[str], flag: str, default=None):
    if flag in args:
        i = args.index(flag)
        val = args[i + 1] if i + 1 < len(args) else default
        del args[i:i + 2]
        return val
    return default


def _flag(args: list[str], flag: str) -> bool:
    if flag in args:
        args.remove(flag)
        return True
    return False


def _floats(args) -> bool:
    try:
        [float(a) for a in args]
        return True
    except ValueError:
        return False


__all__ = [n for n in dir() if not n.startswith('__')]
