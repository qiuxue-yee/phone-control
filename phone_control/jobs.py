"""Background jobs on this PC, shared by study (`phone study start`) and the DeepSeek agent (`phone agent start`).

Every job gets a folder logs/jobs/<kind>-<date>-<time>-<4 hex>/ holding:
    job.json       kind, device serial, worker pid       (written by `launch`)
    control.json   {"mode": "run" | "pause" | "stop"}   (written by the CLI: `set_mode`)
    state.json     what `status` shows                   (written only by the worker: `State`)
    events.jsonl   one line per event                    (`Log`)
    error.txt      the worker's own output
    summary.md     written when the worker ends
Folders older than 7 days are deleted when the next job starts. Graded results and replay material live
elsewhere and are never deleted here.

One device, one job at a time: while a study session watches a device, no agent job starts on it, and the
other way round (`device_busy`). Two devices can each run their own job, even two of the same kind: besides
latest-<kind>.json (the newest job of a kind) each device has run-<kind>-<device tag>.json (`for_device`).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional
from uuid import uuid4

from ._server import ROOT, device_tag

HOME = ROOT / "logs" / "jobs"
KEEP_DAYS = 7
clock = time.monotonic


# ---- small file helpers ----------------------------------------------------------------------------------
def write(path: Path, data) -> None:
    """Atomic JSON write (a reader never sees half a file)."""
    tmp = path.with_suffix("." + uuid4().hex)
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.01)


def read(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


@contextmanager
def locked(home: Path = HOME):
    """One CLI at a time changes jobs (start / pause / stop)."""
    import msvcrt

    home.mkdir(exist_ok=True, parents=True)
    with (home / "control.lock").open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


# ---- which jobs exist and run -------------------------------------------------------------------------------
_children: dict = {}


def _alive(info: Optional[dict]) -> bool:
    if not info or not info.get("pid"):
        return False
    import psutil
    try:
        proc = psutil.Process(info["pid"])
        return proc.create_time() == info.get("created") and proc.is_running()
    except psutil.NoSuchProcess:
        return False


def latest(kind: str, home: Path = HOME) -> tuple[Optional[Path], bool]:
    """(the newest job folder of KIND or None, whether its worker is alive)."""
    for pid, child in list(_children.items()):
        if child.poll() is not None:
            _children.pop(pid, None)
    info = read(home / f"latest-{kind}.json")
    if not info:
        return None, False
    return home / info["id"], _alive(info)


def running(home: Path = HOME) -> list[dict]:
    """Every job whose worker is alive: [{kind, serial, folder}]."""
    out, seen = [], set()
    for f in list(home.glob("latest-*.json")) + list(home.glob("run-*.json")):
        info = read(f)
        if _alive(info) and info["id"] not in seen:
            seen.add(info["id"])
            out.append({"kind": info.get("kind") or f.stem.split("-")[1], "serial": info.get("serial"),
                        "folder": home / info["id"]})
    return out


def for_device(kind: str, serial: Optional[str], home: Path = HOME) -> tuple[Optional[Path], bool]:
    """(the newest KIND job folder on SERIAL or None, whether its worker is alive)."""
    info = read(home / f"run-{kind}-{device_tag(serial) if serial else 'any'}.json")
    if not info:
        return None, False
    return home / info["id"], _alive(info)


def device_busy(serial: Optional[str], kind: str, home: Path = HOME) -> Optional[str]:
    """The kind of another live job on SERIAL (or on an unknown device), else None."""
    for j in running(home):
        if j["kind"] != kind and (not serial or not j["serial"] or j["serial"].lower() == serial.lower()):
            return j["kind"]
    return None


def prune(home: Path = HOME, keep: Optional[Path] = None) -> int:
    """Delete job folders older than KEEP_DAYS (and nothing else). Returns how many."""
    cutoff = time.time() - KEEP_DAYS * 86400
    n = 0
    for d in home.iterdir() if home.exists() else []:
        if d.is_dir() and d != keep and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


# ---- starting and steering a worker ---------------------------------------------------------------------------
def new_folder(kind: str, home: Path = HOME) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    d = home / f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:4]}"
    d.mkdir()
    return d


def launch(kind: str, folder: Path, argv: list[str], opts: dict, serial: Optional[str] = None,
           home: Path = HOME, cwd: Optional[Path] = None) -> subprocess.Popen:
    """Start the worker `python -X utf8 -u ARGV... FOLDER` in the background (no window), OPTS as JSON on its
    stdin, its output in FOLDER/error.txt. Call inside `locked(home)`."""
    prune(home, keep=folder)
    write(folder / "control.json", {"mode": "run"})
    err = (folder / "error.txt").open("w", encoding="utf8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-u", *argv, str(folder)],
        stdin=subprocess.PIPE, stdout=err, stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        cwd=cwd or ROOT, close_fds=True,
    )
    err.close()
    _children[proc.pid] = proc
    import psutil
    info = {"id": folder.name, "kind": kind, "pid": proc.pid, "created": psutil.Process(proc.pid).create_time(),
            "serial": serial}
    write(folder / "job.json", info)
    write(home / f"latest-{kind}.json", info)
    write(home / f"run-{kind}-{device_tag(serial) if serial else 'any'}.json", info)
    proc.stdin.write(json.dumps(opts).encode())
    proc.stdin.close()
    return proc


def set_mode(folder: Path, mode: str) -> None:
    """pause / run / stop: the worker's `Control` thread picks it up within 0.2 s."""
    write(folder / "control.json", {"mode": mode})


class Control:
    """Worker side: follows control.json. `stop` and `paused` are Events; ON_CHANGE(mode) is called on a change."""

    def __init__(self, folder: Path, on_change: Callable[[str], None] = lambda mode: None):
        self.folder, self.on_change = folder, on_change
        self.stop, self.paused = threading.Event(), threading.Event()
        threading.Thread(target=self._run, name="control", daemon=True).start()

    def _run(self):
        while not self.stop.wait(0.2):
            mode = (read(self.folder / "control.json", {}) or {}).get("mode", "run")
            if mode == "stop":
                self.stop.set()
                self.on_change("stop")
            elif (mode == "pause") != self.paused.is_set():
                self.paused.set() if mode == "pause" else self.paused.clear()
                self.on_change(mode)


class State:
    """state.json: what `status` shows. Written only by the worker."""

    def __init__(self, folder: Path, **initial):
        self.file = folder / "state.json"
        self.lock = threading.Lock()
        self.data = {"phase": "connecting", "hint": "", "started": time.time(), **initial}
        self.save()

    def save(self):
        write(self.file, self.data)

    def update(self, **kw):
        with self.lock:
            self.data.update(kw)
            self.save()

    def bump(self, key: str) -> int:
        with self.lock:
            self.data[key] = self.data.get(key, 0) + 1
            self.save()
            return self.data[key]


class Log:
    """events.jsonl: one JSON line per event, with seconds since the start."""

    def __init__(self, folder: Path):
        self.d, self.start, self.lock = folder, clock(), threading.Lock()
        self.skips: list = []
        self.uncertain = 0

    def record(self, event: str, ident=None, **metrics):
        row = dict(event=event, id=ident, t=round(clock() - self.start, 3), **metrics)
        with self.lock, (self.d / "events.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(row, ensure_ascii=False, default=str), file=f)


def report(folder: Optional[Path], status: Callable[[Path], str] = lambda d: "") -> str:
    """What happened in a job, from its own files: summary (or status), event counts, the end of error.txt."""
    if not folder:
        return "暂无记录"
    parts = [f"记录目录 {folder}"]
    if (folder / "summary.md").exists():
        parts.append((folder / "summary.md").read_text(encoding="utf8").strip())
    else:
        parts.append(status(folder))
    counts: dict = {}
    ev = folder / "events.jsonl"
    for line in ev.read_text(encoding="utf8").splitlines() if ev.exists() else []:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        counts[e["event"]] = counts.get(e["event"], 0) + 1
    if counts:
        parts.append("事件 " + "，".join(f"{k} {n}" for k, n in sorted(counts.items())))
    err = folder / "error.txt"
    if err.exists() and err.stat().st_size:
        parts.append("error.txt 末尾：\n" + "\n".join(err.read_text(encoding="utf8", errors="replace").splitlines()[-15:]))
    return "\n".join(parts)


def notify(text: str, title: str = "phone") -> None:
    """One Windows notification. Never blocks; failure is silent."""
    from .toast import notify as _notify
    _notify(text, title)
