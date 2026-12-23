"""Cross-process locks: a Windows named mutex (serve-web ownership) and a file lock (device input, the cost ledger).

* NamedMutex: thread-owned; the OS marks it 'abandoned' when its owner dies, and the next owner is told so.
* FileLock: owned by an open file handle (any thread of the process may release it); the OS releases it when the
  process dies. `state` (a short text kept in the lock file next to the locked byte) lets the next owner see what
  the previous one was doing when it died.
Neither is taken per frame: they guard start / stop of the stream process, one gesture, one ledger write.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional


def state_dir() -> Path:
    """Folder for lock and state files (nothing private is written): the project's logs/run (local, not in the
    repository), else a per-user temp folder. Not %LOCALAPPDATA%: some Windows app containers redirect it per app,
    so programs started from different apps would not see each other's locks. PHONE_STATE_DIR overrides it (the
    offline checks use a temporary folder)."""
    if os.environ.get("PHONE_STATE_DIR"):
        d = Path(os.environ["PHONE_STATE_DIR"])
    else:
        root = Path(__file__).resolve().parents[1]
        d = root / "logs" / "run" if (root / "logs").is_dir() else Path(tempfile.gettempdir()) / "phone-control"
    d.mkdir(parents=True, exist_ok=True)
    return d


class LockTimeout(TimeoutError):
    pass


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _WAIT_OBJECT_0, _WAIT_ABANDONED, _WAIT_TIMEOUT = 0x0, 0x80, 0x102

    class NamedMutex:
        """`with NamedMutex('phone-control-serve-web-8766') as m:` ... `m.abandoned` says the last owner died."""

        def __init__(self, name: str):
            self.name = "Local\\" + name.replace("\\", "_")
            self._h = None
            self.abandoned = False

        def acquire(self, timeout: Optional[float] = None, cancelled: Optional[Callable[[], bool]] = None) -> bool:
            h = _k32.CreateMutexW(None, False, self.name)
            if not h:
                raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                r = _k32.WaitForSingleObject(h, 50)
                if r in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                    self._h, self.abandoned = h, r == _WAIT_ABANDONED
                    return self.abandoned
                if r != _WAIT_TIMEOUT:
                    _k32.CloseHandle(h)
                    raise OSError(ctypes.get_last_error(), "WaitForSingleObject failed")
                if (cancelled is not None and cancelled()) or (deadline is not None and time.monotonic() > deadline):
                    _k32.CloseHandle(h)
                    raise LockTimeout(self.name)

        def release(self):
            h, self._h = self._h, None
            if h:
                _k32.ReleaseMutex(h)
                _k32.CloseHandle(h)

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *exc):
            self.release()
else:                                                     # other systems: a file lock with the same interface
    class NamedMutex:  # type: ignore[no-redef]
        def __init__(self, name: str):
            self._f = FileLock(state_dir() / f"{name}.mutex")
            self.abandoned = False

        def acquire(self, timeout=None, cancelled=None) -> bool:
            self._f.acquire(timeout, cancelled)
            self.abandoned = self._f.previous_state not in ("", "idle")
            self._f.set_state("held")
            return self.abandoned

        def release(self):
            self._f.set_state("idle")
            self._f.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *exc):
            self.release()


_STATE_AT = 64          # the locked byte is 0; the state text lives after it (written only by the lock's owner)


class FileLock:
    """Exclusive lock on byte 0 of PATH. `previous_state` is what the last owner left in the file; an owner that
    died while busy leaves its busy state behind (the OS still releases the lock)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fd: Optional[int] = None
        self.previous_state = ""

    def acquire(self, timeout: Optional[float] = None, cancelled: Optional[Callable[[], bool]] = None,
                poll: float = 0.005) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            try:
                _lock(fd)
                break
            except OSError:
                if (cancelled is not None and cancelled()) or (deadline is not None and time.monotonic() > deadline):
                    os.close(fd)
                    raise LockTimeout(str(self.path)) from None
                time.sleep(poll)
        self._fd = fd
        os.lseek(fd, _STATE_AT, os.SEEK_SET)
        self.previous_state = os.read(fd, 256).split(b"\0")[0].decode("utf-8", "replace").strip()
        return self

    def set_state(self, text: str):
        if self._fd is None:
            raise RuntimeError("not held")
        data = text.encode("utf-8")[:200].ljust(256, b"\0")
        os.lseek(self._fd, _STATE_AT, os.SEEK_SET)
        os.write(self._fd, data)

    def release(self):
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                _unlock(fd)
            finally:
                os.close(fd)

    @property
    def held(self) -> bool:
        return self._fd is not None

    def __enter__(self):
        return self if self._fd is not None else self.acquire()

    def __exit__(self, *exc):
        self.release()


if os.name == "nt":
    import msvcrt

    def _lock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd):
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)

    def _unlock(fd):
        fcntl.lockf(fd, fcntl.LOCK_UN, 1, 0)


def atomic_write(path: Path, data: bytes, tries: int = 20):
    """Write DATA to a unique temporary file in PATH's folder, then replace PATH with it. A reader never sees half a
    file. On Windows a replace can fail for a moment while another process has PATH open: retried briefly."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for i in range(tries):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == tries - 1:
                    raise
                time.sleep(0.01 * (i + 1))
            except OSError as e:
                if getattr(e, "winerror", None) != 17 and e.errno != 18:
                    raise
                # a redirected folder (app container) where a rename between its layers is refused: write in
                # place (the files written here are read under a lock, so no reader sees a half file)
                with open(path, "wb") as f:
                    f.write(data)
                return
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
