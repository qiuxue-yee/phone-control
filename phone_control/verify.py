"""PC-side checks of what a `phone agent` task did. "Done" is decided here, never by the model.

A task card's "verify" field picks one check (JSON):

    {"type": "photos", "from": "2023-06-01", "to": "2024-12-31", "album": "测试", "expect": "trashed"}
        the device's photo library record (PhotoData/Photos.sqlite, copied read-only with its -wal and -shm files):
        expect "trashed": every photo of that range (in ALBUM if given) is in 最近删除 and no other photo went there
                          since the task started;
        expect "kept":    none of them is in 最近删除 and the library did not shrink;
        expect "count":   only counts them (for a screen_count check or the card's danger count).
    {"type": "screen_count", "pattern": "已选择\\s*(\\d+)", "equals": 928}
    {"type": "screen_count", "equals": {"photos": {"from": "...", "to": "...", "album": "..."}}}
        the number the screen shows (OCR on the PC side) equals the number given, or the photo count of that range.
    {"type": "photos", "uuids": "batch.json", "expect": "trashed"}
        the same for an exact list of assets (a JSON list of uuids, or a file holding one): every one of them is in
        最近删除 and no other photo went there since the task started.
    {"type": "album", "album": "待删除", "uuids": "batch.json"}
        the user album holds exactly these assets (none more, none fewer, none in 最近删除).
    {"type": "apps", "has": ["微信"], "lacks": ["某 App"]}       the installed-app list
    {"type": "goodnotes", "folder": "_测试", "has": ["测速1", "文件夹 测速A"], "lacks": ["测速A2"]}
        the names in the GoodNotes folder on screen, read by accessibility in a few seconds (no taps, no model):
        the screen must show FOLDER (its title; "文稿" or "" = the top level, "A/B" = the folder B), every name in
        HAS is a row there and no name in LACKS is. "文稿 X" / "文件夹 X" also checks the kind. LACKS is trusted
        only when the whole list was read (the walk came round).

Every check returns {"ok": bool, "why": "...", ...details}. Photo dates are the PC's local calendar days.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
APPLE_EPOCH = _dt.datetime(2001, 1, 1, tzinfo=_dt.timezone.utc)
DB_FILES = ("Photos.sqlite", "Photos.sqlite-wal", "Photos.sqlite-shm")
COUNT_PATTERN = r"(?:已选择|已选|选择了|删除|所选内容\s*[（(])\s*(\d+)\s*(?:项|个|张|个项目)?"   # iOS 27: 显示所选内容 (N)

Phone = Callable[[str, list], dict]          # (command, args) -> the service's answer


# ---- the photo library record ------------------------------------------------------------------------------
async def _copy_db(serial: str, dest: Path) -> Path:
    """Copy Photos.sqlite with -wal and -shm from the device (AFC, read-only) into DEST. Returns the db path."""
    sys.path.insert(0, str(ROOT))
    from phone_control.backup import ReadOnlyAFC, _with_device

    async def job(afc: ReadOnlyAFC):
        dest.mkdir(parents=True, exist_ok=True)
        for name in DB_FILES:
            path = f"PhotoData/{name}"
            try:
                st = await afc.stat(path)
            except Exception:  # noqa: BLE001  (no -wal / -shm right now is normal)
                (dest / name).unlink(missing_ok=True)
                continue
            size = int(st.get("st_size", 0))
            h = await afc.fopen(path, "r")
            try:
                with open(dest / name, "wb") as f:
                    got = 0
                    while got < size:
                        block = await afc.fread(h, min(4 << 20, size - got))
                        if not block:
                            break
                        f.write(block)
                        got += len(block)
            finally:
                await afc.fclose(h)
        return dest / "Photos.sqlite"
    return await _with_device(serial, job)


def copy_photo_db(serial: str, dest: Path) -> Path:
    return asyncio.run(_copy_db(serial, dest))


def _day(seconds: Optional[float]) -> Optional[str]:
    if seconds is None:
        return None
    return (APPLE_EPOCH + _dt.timedelta(seconds=float(seconds))).astimezone().strftime("%Y-%m-%d")


def _album_join(con: sqlite3.Connection) -> Optional[tuple[str, str, str]]:
    """(table, album column, asset column) of the album <-> asset join table: its numbers differ by iOS version."""
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Z\\_%ASSETS' ESCAPE '\\'"):
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({name})")]
        alb = [c for c in cols if re.fullmatch(r"Z_\d+ALBUMS", c)]
        ast = [c for c in cols if re.fullmatch(r"Z_\d+ASSETS", c)]
        if alb and ast:
            return name, alb[0], ast[0]
    return None


def photo_rows(db: Path, album: Optional[str] = None) -> list[dict]:
    """Every photo / video: uuid, day, trashed. With ALBUM: only that user album's (by exact title). Without those the
    library grid does not show (shared with you, the rest of a burst): 71 on the iPhone 12-22, a count never matched."""
    uri = f"file:{db.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        if album:
            join = _album_join(con)
            if not join:
                raise RuntimeError("Photos.sqlite: album table not found")
            t, ac, sc = join
            ids = [r[0] for r in con.execute("SELECT Z_PK FROM ZGENERICALBUM WHERE ZTITLE = ? AND "
                                             "COALESCE(ZTRASHEDSTATE, 0) = 0", (album,))]
            if not ids:
                raise LookupError(f"no album called {album!r}")
            q = (f"SELECT a.ZUUID, a.ZDATECREATED, a.ZTRASHEDSTATE FROM ZASSET a JOIN {t} j ON j.{sc} = a.Z_PK "
                 f"WHERE j.{ac} IN ({','.join('?' * len(ids))})")
            rows = con.execute(q, ids).fetchall()
        else:
            rows = con.execute("SELECT ZUUID, ZDATECREATED, ZTRASHEDSTATE FROM ZASSET WHERE "
                               "COALESCE(ZVISIBILITYSTATE, 0) = 0 OR ZTRASHEDSTATE = 1").fetchall()
    finally:
        con.close()
    return [{"uuid": u, "day": _day(d), "trashed": bool(tr)} for u, d, tr in rows]


def asset_table(db: Path) -> list[dict]:
    """Every asset with what matching a backed-up file to it needs: uuid, name (the original file name), filename,
    directory, kind (0 photo, 1 video), size (original bytes), local (capture time in the device's own time zone,
    naive), edited, burst (uuid or None), burst_pick, visible (shown in the library grid), trashed."""
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT a.ZUUID, a.ZFILENAME, a.ZDIRECTORY, a.ZKIND, a.ZDATECREATED, a.ZADJUSTMENTTIMESTAMP, "
            "a.ZAVALANCHEUUID, a.ZAVALANCHEPICKTYPE, a.ZVISIBILITYSTATE, a.ZTRASHEDSTATE, b.ZORIGINALFILENAME, "
            "b.ZORIGINALFILESIZE, b.ZTIMEZONEOFFSET FROM ZASSET a "
            "LEFT JOIN ZADDITIONALASSETATTRIBUTES b ON b.ZASSET = a.Z_PK").fetchall()
    finally:
        con.close()
    out = []
    naive = _dt.datetime(2001, 1, 1)
    for u, fn, d, kind, created, adj, burst, pick, vis, tr, ofn, size, tz in rows:
        local = naive + _dt.timedelta(seconds=float(created) + float(tz or 0)) if created is not None else None
        out.append({"uuid": u, "name": ofn or fn, "filename": fn, "directory": d, "kind": kind, "size": size,
                    "local": local, "edited": adj is not None, "burst": burst, "burst_pick": pick,
                    "visible": not vis, "trashed": bool(tr)})
    return out


def in_range(rows: list[dict], start: Optional[str], end: Optional[str]) -> list[dict]:
    return [r for r in rows if r["day"] and (not start or r["day"] >= start) and (not end or r["day"] <= end)]


def check_photos(spec: dict, now: list[dict], before: Optional[list[dict]] = None,
                 now_album: Optional[list[dict]] = None) -> dict:
    """SPEC's expectation against the library NOW (all photos), BEFORE (all photos when the task started) and
    NOW_ALBUM (the album's photos, when SPEC names one)."""
    scope = now_album if spec.get("album") else now
    if spec.get("uuids") is not None:                 # an exact list of assets (a delete batch)
        want = {u.upper() for u in _uuids(spec)}
        chosen = [r for r in scope if r["uuid"].upper() in want]
        if len(chosen) != len(want):
            return {"ok": False, "why": f"{len(want) - len(chosen)} 张名单里的照片在图库里找不到", "count": len(chosen),
                    "expect": spec.get("expect", "count"), "missing_from_library": len(want) - len(chosen)}
    else:
        chosen = in_range(scope, spec.get("from"), spec.get("to"))
    expect = spec.get("expect", "count")
    count = len(chosen) if expect != "count" else len([r for r in chosen if not r["trashed"]])
    out = {"count": count, "expect": expect}
    if expect == "count":
        return {"ok": True, "why": f"{count} 张在范围内（不算最近删除里的）", **out}
    ids = {r["uuid"] for r in chosen}
    trashed_now = {r["uuid"] for r in now if r["trashed"]}
    trashed_before = {r["uuid"] for r in (before or []) if r["trashed"]}
    if expect == "trashed":
        missing = len(ids - trashed_now)
        others = len(trashed_now - trashed_before - ids)
        out.update(missing=missing, others=others)
        if missing or others:
            return {"ok": False, "why": f"范围内还有 {missing} 张不在最近删除；范围外多了 {others} 张进了最近删除", **out}
        return {"ok": True, "why": f"范围内 {count} 张都在最近删除，别的照片没动", **out}
    if expect == "kept":
        gone = len(ids & trashed_now)
        shrunk = before is not None and len([r for r in now if not r["trashed"]]) < len([r for r in before if not r["trashed"]])
        out.update(trashed=gone, shrunk=bool(shrunk))
        if gone or shrunk:
            return {"ok": False, "why": f"范围内有 {gone} 张进了最近删除" + ("；图库变少了" if shrunk else ""), **out}
        return {"ok": True, "why": f"范围内 {count} 张都还在", **out}
    return {"ok": False, "why": f"unknown expect {expect!r}", **out}


def _uuids(spec: dict) -> list[str]:
    """SPEC's exact asset list: "uuids": [..] or a file (JSON list, or {"uuids": [..]})."""
    u = spec.get("uuids")
    if isinstance(u, str):
        data = json.loads(Path(u).read_text(encoding="utf-8"))
        u = data.get("uuids") if isinstance(data, dict) else data
    return list(u or [])


def check_album(spec: dict, album_rows: list[dict]) -> dict:
    """The user album holds exactly SPEC's assets ("uuids"), none of them in 最近删除."""
    want = {u.upper() for u in _uuids(spec)}
    have = {r["uuid"].upper() for r in album_rows if not r["trashed"]}
    missing, extra = len(want - have), len(have - want)
    out = {"count": len(have), "want": len(want), "missing": missing, "extra": extra}
    if missing or extra:
        return {"ok": False, "why": f"相簿里 {len(have)} 张：少 {missing} 张、多 {extra} 张（应正好 {len(want)} 张）", **out}
    return {"ok": True, "why": f"相簿里正好是名单上的 {len(want)} 张", **out}


# ---- GoodNotes: the names in one folder ------------------------------------------------------------------
GN_KINDS = ("文稿", "文件夹")
GN_TOP = "文稿"                                   # the title of the library's top level


def _gn_want(name: str) -> tuple[Optional[str], str]:
    """'文件夹 A' -> ('文件夹', 'A'); 'A' -> (None, 'A')."""
    for k in GN_KINDS:
        if name.startswith(k + " "):
            return k, name[len(k) + 1:].strip()
    return None, name.strip()


def goodnotes_rows(captions: list[str]) -> tuple[Optional[str], list[tuple[str, str]]]:
    """(the title of the level on screen, [(kind, name), ...] of its rows) from accessibility captions."""
    title, rows = None, []
    for c in captions or []:
        parts = (c or "").split(", ")
        head = parts[0]
        if title is None and "标题" in parts[1:]:
            title = head
            continue
        for k in GN_KINDS:
            if head.startswith(k + " "):
                rows.append((k, head[len(k) + 1:]))
    return title, rows


def check_goodnotes(spec: dict, captions: list[str], walk_end: Optional[str] = "wrapped") -> dict:
    folder = str(spec.get("folder") or "").strip("/")
    want_title = folder.split("/")[-1] if folder else GN_TOP
    title, rows = goodnotes_rows(captions)
    out = {"title": title, "rows": len(rows), "walk_end": walk_end}
    if title != want_title:
        where = f"屏幕现在在「{title}」" if title else "屏幕现在不是 GoodNotes 的文稿列表（可能在笔记本里或弹窗上）"
        inside = any(n == want_title and k == "文件夹" for k, n in rows)
        hint = f"：「{want_title}」就在这一层，点进去再说做完" if inside else f"：先回到「{want_title}」文件夹再说做完"
        return {"ok": False, "why": f"{where}，不在「{want_title}」" + hint, **out}

    def present(name: str) -> int:
        kind, nm = _gn_want(name)
        return sum(1 for k, n in rows if n == nm and (kind is None or k == kind))
    missing = [n for n in spec.get("has") or [] if not present(n)]
    still = [n for n in spec.get("lacks") or [] if present(n)]
    complete = walk_end == "wrapped"
    out.update(missing=missing, still_there=still, complete=complete)
    if missing or still:
        why = "；".join(x for x in (f"「{want_title}」里没有 {missing}" if missing else "",
                                    f"「{want_title}」里还有 {still}" if still else "") if x)
        return {"ok": False, "why": why, **out}
    if spec.get("lacks") and not complete:
        return {"ok": False, "why": f"「{want_title}」的列表没读全（{walk_end}），没法确认哪些不在", **out}
    return {"ok": True, "why": f"「{want_title}」里 {len(rows)} 项：该在的都在，不该在的都不在", **out}


# ---- reading a number off the screen --------------------------------------------------------------------
def numbers_on_screen(items: list[dict], pattern: str = COUNT_PATTERN) -> list[int]:
    """Every number PATTERN finds in the OCR lines (spaces inside a line ignored)."""
    out = []
    for it in items or []:
        text = re.sub(r"\s+", "", str(it.get("text", "")))
        out += [int(m) for m in re.findall(pattern.replace(r"\s*", ""), text)]
    return out


# ---- the one entry -------------------------------------------------------------------------------------------
class Checker:
    """Runs a card's check. PHONE answers service commands; SERIAL is the device; HOME the job folder (db copies)."""

    def __init__(self, spec: Optional[dict], phone: Phone, serial: Optional[str], home: Path,
                 copy_db: Callable[[str, Path], Path] = copy_photo_db):
        self.spec, self.phone, self.serial, self.home, self.copy_db = spec or {}, phone, serial, home, copy_db
        self.before: Optional[list[dict]] = None
        self.keep_before: Optional[list[dict]] = None   # a resumed job: the library as the first run found it

    def _photos(self, album: Optional[str] = None) -> tuple[list[dict], Optional[list[dict]]]:
        if not self.serial:
            raise RuntimeError("no device serial for the photo library check")
        db = self.copy_db(self.serial, self.home / "photos-db")
        return photo_rows(db), (photo_rows(db, album) if album else None)

    def start(self) -> Optional[dict]:
        """Before the task: remember the library (photo checks only). Returns a short note or None."""
        spec = self._photo_spec()
        if not spec:
            return None
        try:
            allp, alb = self._photos(spec.get("album"))
        except LookupError:                            # the album is made by the task itself
            allp, alb = self._photos(None)[0], []
        self.before = self.keep_before if self.keep_before is not None else allp
        try:
            (self.home / "before.json").write_text(json.dumps(self.before), encoding="utf-8")
        except OSError:
            pass
        if spec.get("uuids") is not None:
            want = {u.upper() for u in _uuids(spec)}
            chosen = [r for r in allp if r["uuid"].upper() in want]
        else:
            chosen = in_range(alb if spec.get("album") else allp, spec.get("from"), spec.get("to"))
        return {"photos_total": len(allp), "in_range": len([r for r in chosen if not r["trashed"]]),
                "trashed_before": len([r for r in allp if r["trashed"]])}

    def _photo_spec(self) -> Optional[dict]:
        if self.spec.get("type") in ("photos", "album"):
            return self.spec
        eq = self.spec.get("equals")
        if self.spec.get("type") == "screen_count" and isinstance(eq, dict) and "photos" in eq:
            return {**eq["photos"], "expect": "count"}
        return None

    def expected_count(self) -> Optional[int]:
        """The number the card's check stands for (screen_count's equals, or the photo count of the range)."""
        eq = self.spec.get("equals")
        if isinstance(eq, int):
            return eq
        spec = self._photo_spec()
        if spec and spec.get("uuids") is not None:
            return len(_uuids(spec))                   # an exact list: its length (album or delete batch)
        if spec:
            allp, alb = self._photos(spec.get("album"))
            return len([r for r in in_range(alb if spec.get("album") else allp, spec.get("from"), spec.get("to"))
                        if not r["trashed"]])
        return None

    def run(self) -> dict:
        t = self.spec.get("type")
        try:
            if not t:
                return {"ok": True, "why": "卡上没写电脑核对（只按模型的话算完成）", "unchecked": True}
            if t == "photos":
                allp, alb = self._photos(self.spec.get("album"))
                return check_photos(self.spec, allp, self.before, alb)
            if t == "album":
                try:
                    _, alb = self._photos(self.spec["album"])
                except LookupError:
                    return {"ok": False, "why": f"没有叫「{self.spec['album']}」的相簿"}
                return check_album(self.spec, alb or [])
            if t == "screen_count":
                want = self.expected_count()
                r = self.phone("look", [])
                items = r.get("result") if r.get("ok") and isinstance(r.get("result"), list) else []
                seen = numbers_on_screen(items, self.spec.get("pattern") or COUNT_PATTERN)
                ok = bool(seen) and want is not None and all(n == want for n in seen)
                return {"ok": ok, "why": f"屏幕上的数 {seen or '没读到'}，应为 {want}", "seen": seen, "want": want}
            if t == "apps":
                r = self.phone("apps", [])
                names = set(r.get("result") or []) if r.get("ok") else set()
                if not names:
                    return {"ok": False, "why": f"读不到已安装列表：{r.get('error')}"}
                has = [a for a in self.spec.get("has", []) if a not in names]
                lacks = [a for a in self.spec.get("lacks", []) if a in names]
                ok = not has and not lacks
                return {"ok": ok, "why": "已安装列表符合" if ok else f"缺 {has}，还在 {lacks}", "missing": has,
                        "still_there": lacks}
            if t == "goodnotes":
                r = self.phone("elements", ["--walk"])
                rep = r.get("result") if r.get("ok") else None
                try:
                    self.phone("ax-off", [])                 # hide the green outline; menus work again after it
                except Exception:  # noqa: BLE001
                    pass
                if not isinstance(rep, dict) or not isinstance(rep.get("captions"), list):
                    return {"ok": False, "why": f"读不到屏幕上的名字：{r.get('error') or rep}"}
                return check_goodnotes(self.spec, rep["captions"], rep.get("walk_end"))
            return {"ok": False, "why": f"不认识的核对类型 {t!r}"}
        except Exception as e:  # noqa: BLE001  (a check that cannot run is a failed check)
            return {"ok": False, "why": f"核对没做成：{type(e).__name__}: {e}"[:300]}


def run_check(spec: dict, phone: Phone, serial: Optional[str], home: Path) -> dict:
    return Checker(spec, phone, serial, home).run()


def _cli(argv: list[str]) -> int:
    """python -m phone_control.verify photos SERIAL [ALBUM]: albums and counts (read-only), for writing cards."""
    if len(argv) >= 2 and argv[0] == "photos":
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            db = copy_photo_db(argv[1], Path(t))
            rows = photo_rows(db, argv[2] if len(argv) > 2 else None)
        days: dict[str, int] = {}
        for r in rows:
            if not r["trashed"] and r["day"]:
                days[r["day"][:7]] = days.get(r["day"][:7], 0) + 1
        print(json.dumps({"total": len(rows), "trashed": sum(r["trashed"] for r in rows), "by_month": days},
                         ensure_ascii=False, indent=1))
        return 0
    print(_cli.__doc__)
    return 2


def albums(db: Path) -> list[dict]:
    """User albums with their photo counts (titles are private: print them only to the user)."""
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        join = _album_join(con)
        rows = con.execute("SELECT Z_PK, ZTITLE FROM ZGENERICALBUM WHERE ZTITLE IS NOT NULL AND "
                           "COALESCE(ZTRASHEDSTATE, 0) = 0").fetchall()
        out = []
        for pk, title in rows:
            n = con.execute(f"SELECT COUNT(*) FROM {join[0]} WHERE {join[1]} = ?", (pk,)).fetchone()[0] if join else None
            out.append({"title": title, "count": n})
        return out
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))


__all__: list[Any] = ["Checker", "run_check", "check_photos", "check_album", "photo_rows", "asset_table",
                      "numbers_on_screen", "copy_photo_db", "check_goodnotes", "goodnotes_rows"]
