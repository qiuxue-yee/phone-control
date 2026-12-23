"""phone backup — copy the device's photo files (DCIM) to this PC, incrementally, read-only on the device.

    phone backup --device iphone --dry-run      list what would be copied and how much; copies nothing
    phone backup --device iphone                copy what is new, verify every copy, add it to the manifest
    phone backup --device ipad --verify         report: device files vs the manifest vs the files on disk
    phone backup ... --dest DIR --manifest CSV  where to put the files / the list of what is backed up
    phone backup ... --rehash                   with --verify: also recompute SHA-1 of every local copy

Where the files go: --dest / --manifest, else personal/backup.json, keyed by device class or serial:
    {"iphone": {"dest": "D:\\\\Photos\\\\iPhone", "manifest": "D:\\\\Photos\\\\manifest.csv"}, "ipad": {...}}
Files land in DEST\\YYYY\\MM\\NAME (month the file was created on the device). The manifest is a CSV with
Folder,Name,Size,RelativePath,SHA1 (RelativePath relative to DEST, backslashes).

Rules:
  * Already backed up = the manifest has a row with the same file name and byte size (counted per row, so two
    device files of the same name and size need two rows), or, failing that, a row of the same byte size whose
    SHA-1 equals the device file's (read and hashed, not copied). The second rule finds files an older backup
    stored under another name (Windows' own import keeps names like WYGY5845.JPG where AFC shows IMG_0345.JPG).
  * Every copy: streamed to DEST\\.incoming\\NAME.part while hashing, length checked against the device,
    renamed into place, read back and hashed again; only when both SHA-1 agree is the row appended.
  * The device is only read: the AFC connection is wrapped so that nothing but list / stat / open-for-read /
    read / close can be called. Nothing on the device is ever deleted, renamed or written.
  * Stopped half-way (cable out, Ctrl+C)? Run it again: finished files are in the manifest, a leftover .part
    is thrown away and that file copied again.
"""
from __future__ import annotations

import asyncio
import csv
import datetime as _dt
import hashlib
import inspect
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "personal" / "backup.json"
FIELDS = ["Folder", "Name", "Size", "RelativePath", "SHA1"]
CHUNK = 4 * 1024 * 1024
DCIM_DIR = re.compile(r"^\d{3}[A-Z]+$")          # 100APPLE, 113APPLE, 100CLOUD ... (not .MISC)
INCOMING = ".incoming"


async def _aw(x):
    return await x if inspect.isawaitable(x) else x


class ReadOnlyAFC:
    """The only door to the device's files: list, stat, open for reading, read, close. Anything else raises."""
    _ALLOWED = ("listdir", "stat", "fopen", "fread", "fclose")

    def __init__(self, afc):
        object.__setattr__(self, "_afc", afc)

    async def listdir(self, path: str) -> list[str]:
        return [n for n in await _aw(self._afc.listdir(path)) if n not in (".", "..")]

    async def stat(self, path: str) -> dict:
        return await _aw(self._afc.stat(path))

    async def fopen(self, path: str, mode: str = "r") -> int:
        if mode != "r":
            raise PermissionError("backup opens device files for reading only")
        return await _aw(self._afc.fopen(path, "r"))

    async def fread(self, handle: int, size: int) -> bytes:
        return await _aw(self._afc.fread(handle, size))

    async def fclose(self, handle: int) -> None:
        await _aw(self._afc.fclose(handle))

    def __getattr__(self, name):
        raise PermissionError(f"backup never calls {name!r} on the device (read-only)")

    def __setattr__(self, name, value):
        raise PermissionError("read-only")


# ---------------------------------------------------------------------------- the device side
async def list_dcim(afc: ReadOnlyAFC, concurrency: int = 16) -> list[dict]:
    """Every file under DCIM/1xxXXXX/: {folder, name, path, size, created (datetime)}."""
    folders = sorted(f for f in await afc.listdir("DCIM") if DCIM_DIR.match(f))
    paths = []
    for folder in folders:
        for name in sorted(await afc.listdir(f"DCIM/{folder}")):
            paths.append((folder, name))
    sem = asyncio.Semaphore(concurrency)

    async def one(folder, name):
        async with sem:
            st = await afc.stat(f"DCIM/{folder}/{name}")
        if st.get("st_ifmt") not in (None, "S_IFREG"):
            return None
        created = st.get("st_birthtime") or st.get("st_mtime")
        return {"folder": folder, "name": name, "path": f"DCIM/{folder}/{name}", "size": int(st["st_size"]),
                "created": created if isinstance(created, _dt.datetime) else None}
    rows = await asyncio.gather(*(one(f, n) for f, n in paths))
    return [r for r in rows if r]


# ---------------------------------------------------------------------------- the PC side
def read_manifest(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def append_manifest(path: Path, row: dict) -> None:
    """One row, flushed to disk at once (a stop right after leaves a complete manifest)."""
    new = not path.exists() or path.stat().st_size == 0
    if not new:
        with open(path, "rb") as f:                       # make sure the last row ends with a newline
            f.seek(-1, os.SEEK_END)
            needs_nl = f.read(1) not in (b"\n", b"\r")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        if not new and needs_nl:
            f.write("\r\n")
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\r\n")
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in FIELDS})
        f.flush()
        os.fsync(f.fileno())


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest().upper()


def match(device_files: list[dict], manifest: list[dict]) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """(matched pairs (device file, manifest row), device files not backed up). Name + byte size, per row."""
    pool: dict[tuple[str, int], list[dict]] = {}
    for row in manifest:
        try:
            pool.setdefault((row["Name"], int(row["Size"])), []).append(row)
        except (KeyError, ValueError):
            continue
    done, todo = [], []
    for f in device_files:
        rows = pool.get((f["name"], f["size"]))
        if rows:
            done.append((f, rows.pop(0)))
        else:
            todo.append(f)
    return done, todo


async def device_sha1(afc: ReadOnlyAFC, f: dict) -> str:
    h = hashlib.sha1()
    got = 0
    handle = await afc.fopen(f["path"], "r")
    try:
        while got < f["size"]:
            block = await afc.fread(handle, min(CHUNK, f["size"] - got))
            if not block:
                break
            h.update(block)
            got += len(block)
    finally:
        await afc.fclose(handle)
    if got != f["size"]:
        raise IOError(f"short read on {f['path']}")
    return h.hexdigest().upper()


async def match_by_content(afc: ReadOnlyAFC, todo: list[dict], done: list[tuple[dict, dict]],
                           manifest: list[dict], say: Callable[[str], Any] = lambda s: None
                           ) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """For files without a name match: a manifest row not matched yet, of the same size and the same SHA-1."""
    used = {id(r) for _, r in done}
    by_size: dict[int, list[dict]] = {}
    for r in manifest:
        if id(r) not in used and r.get("SHA1"):
            try:
                by_size.setdefault(int(r["Size"]), []).append(r)
            except ValueError:
                continue
    found, still = [], []
    cands = [f for f in todo if by_size.get(f["size"])]
    if cands:
        say(f"checking {len(cands)} files by content ({sum(f['size'] for f in cands) / 1e9:.2f} GB read, nothing copied)...")
    for f in todo:
        rows = by_size.get(f["size"])
        if not rows:
            still.append(f); continue
        digest = await device_sha1(afc, f)
        hit = next((r for r in rows if r["SHA1"].upper() == digest), None)
        if hit:
            rows.remove(hit)
            found.append((f, hit))
        else:
            still.append(f)
    return found, still


def month_dir(f: dict) -> str:
    t = f.get("created") or _dt.datetime.now()
    return f"{t.year:04d}\\{t.month:02d}"


def target_for(dest: Path, f: dict, taken: set[str]) -> str:
    """RelativePath for a new copy: YYYY\\MM\\NAME, or NAME~2, ~3 ... when that name is already used there."""
    stem, ext = os.path.splitext(f["name"])
    n = 1
    while True:
        name = f["name"] if n == 1 else f"{stem}~{n}{ext}"
        rel = f"{month_dir(f)}\\{name}"
        if rel.lower() not in taken and not (dest / rel.replace("\\", os.sep)).exists():
            return rel
        n += 1


def _lock(dest: Path):
    """One backup at a time per destination (released when the process ends, even on a crash)."""
    dest.mkdir(parents=True, exist_ok=True)
    fh = open(dest / ".backup.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise RuntimeError("another backup into this folder is running")
    return fh


# ---------------------------------------------------------------------------- copy one file
async def copy_one(afc: ReadOnlyAFC, f: dict, dest: Path, rel: str) -> dict:
    """Device file -> DEST\\rel. Returns the manifest row; raises (and leaves no file at rel) on any doubt."""
    inc = dest / INCOMING
    inc.mkdir(parents=True, exist_ok=True)
    part = inc / (f["name"] + ".part")
    part.unlink(missing_ok=True)
    h = hashlib.sha1()
    got = 0
    handle = await afc.fopen(f["path"], "r")
    try:
        with open(part, "wb") as out:
            while got < f["size"]:
                block = await afc.fread(handle, min(CHUNK, f["size"] - got))
                if not block:
                    break
                h.update(block)
                out.write(block)
                got += len(block)
            out.flush()
            os.fsync(out.fileno())
    finally:
        await afc.fclose(handle)
    if got != f["size"] or part.stat().st_size != f["size"]:
        part.unlink(missing_ok=True)
        raise IOError(f"length mismatch for {f['path']}: device {f['size']}, got {got}")
    final = dest / rel.replace("\\", os.sep)
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part, final)
    sha_stream, sha_disk = h.hexdigest().upper(), sha1_file(final)
    if sha_stream != sha_disk:
        # the bytes on disk are not the bytes read from the device: keep nothing that looks backed up
        bad = inc / (Path(rel).name + ".bad")
        os.replace(final, bad)
        raise IOError(f"SHA-1 mismatch after writing {rel} (kept as {bad.name})")
    if f.get("created"):
        ts = f["created"].timestamp()
        os.utime(final, (ts, ts))
    return {"Folder": f["folder"], "Name": f["name"], "Size": str(f["size"]), "RelativePath": rel, "SHA1": sha_disk}


# ---------------------------------------------------------------------------- the three modes
def _summary(files: list[dict]) -> dict:
    by_folder: dict[str, list[int]] = {}
    by_month: dict[str, list[int]] = {}
    for f in files:
        for d, k in ((by_folder, f["folder"]), (by_month, month_dir(f).replace("\\", "-"))):
            v = d.setdefault(k, [0, 0]); v[0] += 1; v[1] += f["size"]
    fmt = lambda d: {k: {"files": v[0], "GB": round(v[1] / 1e9, 3)} for k, v in sorted(d.items())}
    return {"files": len(files), "bytes": sum(f["size"] for f in files),
            "GB": round(sum(f["size"] for f in files) / 1e9, 3), "by_folder": fmt(by_folder), "by_month": fmt(by_month)}


async def run_backup(afc, dest: Path, manifest_path: Path, dry_run: bool = False, limit: Optional[int] = None,
                     say: Callable[[str], Any] = lambda s: None, device_files: Optional[list[dict]] = None) -> dict:
    afc = afc if isinstance(afc, ReadOnlyAFC) else ReadOnlyAFC(afc)
    t0 = time.monotonic()
    files = device_files if device_files is not None else await list_dcim(afc)
    manifest = read_manifest(manifest_path)
    done, todo = match(files, manifest)
    by_content, todo = await match_by_content(afc, todo, done, manifest, say)
    if limit is not None:
        todo = todo[:limit]
    out: dict[str, Any] = {"device_files": len(files), "already_backed_up": len(done) + len(by_content),
                           "same_content_other_name": len(by_content),
                           "to_copy": _summary(todo), "dest": str(dest), "manifest": str(manifest_path)}
    need = sum(f["size"] for f in todo)
    probe = dest if dest.exists() else next((p for p in dest.parents if p.exists()), dest)
    free = shutil.disk_usage(probe).free
    out["free_GB"] = round(free / 1e9, 1)
    if dry_run:
        out["dry_run"] = True
        out["first"] = [f"{f['folder']}/{f['name']} ({f['size']:,} B)" for f in todo[:15]]
        out["secs"] = round(time.monotonic() - t0, 1)
        return out
    if need + 1_000_000_000 > free:
        out["error"] = f"not enough free space: need {need / 1e9:.1f} GB + 1 GB margin, free {free / 1e9:.1f} GB"
        return out
    lock = _lock(dest)
    copied, failed, copied_bytes = [], [], 0
    try:
        taken = {r.get("RelativePath", "").lower() for r in read_manifest(manifest_path)}
        for i, f in enumerate(todo, 1):
            rel = target_for(dest, f, taken)
            try:
                row = await copy_one(afc, f, dest, rel)
            except (IOError, OSError) as e:
                failed.append({"file": f["path"], "error": str(e)})
                say(f"FAILED {f['path']}: {e}")
                if len(failed) >= 5 and not copied:
                    break                                       # the connection is probably gone
                continue
            append_manifest(manifest_path, row)
            taken.add(rel.lower())
            copied.append(rel)
            copied_bytes += f["size"]
            if i % 25 == 0 or i == len(todo):
                say(f"{i}/{len(todo)} files, {copied_bytes / 1e9:.2f} GB")
    finally:
        lock.close()
        inc = dest / INCOMING
        if inc.exists() and not any(inc.iterdir()):
            inc.rmdir()
    out.update({"copied": len(copied), "copied_GB": round(copied_bytes / 1e9, 3), "failed": failed,
                "secs": round(time.monotonic() - t0, 1)})
    log = manifest_path.parent / f"backup-log-{time.strftime('%Y%m%d-%H%M%S')}.json"
    log.write_text(json.dumps({**out, "copied_files": copied}, ensure_ascii=False, indent=1), encoding="utf-8")
    out["log"] = str(log)
    return out


async def run_verify(afc, dest: Path, manifest_path: Path, rehash: bool = False,
                     device_files: Optional[list[dict]] = None) -> dict:
    """Is every device file in the manifest, and is each one's copy on disk with the right size (and SHA-1)?"""
    afc = afc if isinstance(afc, ReadOnlyAFC) else ReadOnlyAFC(afc)
    files = device_files if device_files is not None else await list_dcim(afc)
    manifest = read_manifest(manifest_path)
    done, todo = match(files, manifest)
    by_content, todo = await match_by_content(afc, todo, done, manifest)
    bad = []
    for f, row in done + by_content:
        p = dest / row["RelativePath"].replace("\\", os.sep)
        if not p.exists():
            bad.append({"file": f["path"], "pc": row["RelativePath"], "problem": "missing on PC"})
        elif p.stat().st_size != f["size"]:
            bad.append({"file": f["path"], "pc": row["RelativePath"], "problem": "size differs"})
        elif rehash and row.get("SHA1") and sha1_file(p) != row["SHA1"].upper():
            bad.append({"file": f["path"], "pc": row["RelativePath"], "problem": "SHA-1 differs"})
    return {"device_files": len(files), "device_bytes": sum(f["size"] for f in files),
            "backed_up_and_checked": len(done) + len(by_content) - len(bad), "same_content_other_name": len(by_content),
            "not_backed_up": len(todo), "bad_copies": len(bad),
            "mismatches": len(todo) + len(bad), "rehash": rehash, "manifest_rows": len(manifest),
            "not_backed_up_files": [f"{f['path']} ({f['size']:,} B)" for f in todo[:50]], "bad": bad[:50]}


# ---------------------------------------------------------------------------- CLI
def _config_for(serial: str, device_class: str) -> dict:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cfg.get(serial) or cfg.get(device_class) or {}


def _opt(args: list[str], flag: str) -> Optional[str]:
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1]
    return None


async def _with_device(serial: str, job):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService
    async with await create_using_usbmux(serial=serial) as ld:
        async with AfcService(lockdown=ld) as afc:
            return await job(ReadOnlyAFC(afc))


def main(args: list[str], serial: str, device_class: str) -> int:
    if args and args[0] in ("help", "-h", "--help"):
        print(__doc__); return 0
    cfg = _config_for(serial, device_class)
    dest = _opt(args, "--dest") or cfg.get("dest")
    manifest = _opt(args, "--manifest") or cfg.get("manifest")
    if not dest or not manifest:
        print(f"ERROR: where should the {device_class or 'device'} files go? Pass --dest DIR --manifest CSV, "
              f"or add them to {CONFIG.relative_to(ROOT)} (see `phone backup help`)."); return 2
    dest_p, man_p = Path(dest), Path(manifest)
    limit = _opt(args, "--limit")
    say = lambda s: print(s, file=sys.stderr, flush=True)
    if "--verify" in args:
        job = lambda afc: run_verify(afc, dest_p, man_p, rehash="--rehash" in args)
    else:
        job = lambda afc: run_backup(afc, dest_p, man_p, dry_run="--dry-run" in args,
                                     limit=int(limit) if limit else None, say=say)
    say(f"reading DCIM on the {device_class or serial} (read-only)...")
    out = asyncio.run(_with_device(serial, job))
    out = {"device": device_class or None, **out}
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    if out.get("error") or out.get("failed"):
        return 1
    if "--verify" in args and out.get("mismatches"):
        return 1
    return 0
