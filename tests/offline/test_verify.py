"""phone_control.verify: the PC-side checks on a made-up Photos.sqlite, the screen count and the app list."""
import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from phone_control import verify  # noqa: E402


def secs(day: str) -> float:
    d = dt.datetime.strptime(day + " 12:00", "%Y-%m-%d %H:%M").astimezone()
    return (d - verify.APPLE_EPOCH).total_seconds()


def make_db(path: Path, photos: list[tuple[str, str, int, bool]]):
    """photos: (uuid, day, trashed, in album 测试)."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZDATECREATED REAL, ZTRASHEDSTATE INTEGER,
            ZVISIBILITYSTATE INTEGER DEFAULT 0);
        CREATE TABLE ZGENERICALBUM (Z_PK INTEGER PRIMARY KEY, ZTITLE TEXT, ZTRASHEDSTATE INTEGER);
        CREATE TABLE Z_33ASSETS (Z_33ALBUMS INTEGER, Z_3ASSETS INTEGER, Z_FOK_3ASSETS INTEGER);
        INSERT INTO ZGENERICALBUM VALUES (1, '测试', 0), (2, '别的', 0);
    """)
    for i, (u, day, tr, alb) in enumerate(photos, 1):
        con.execute("INSERT INTO ZASSET (Z_PK, ZUUID, ZDATECREATED, ZTRASHEDSTATE) VALUES (?, ?, ?, ?)", (i, u, secs(day), tr))
        if alb:
            con.execute("INSERT INTO Z_33ASSETS VALUES (1, ?, 0)", (i,))
    con.commit()
    con.close()


class Photos(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db = Path(t.name) / "Photos.sqlite"
        self.photos = [("a", "2024-03-01", 0, True), ("b", "2024-03-15", 0, True), ("c", "2024-04-02", 0, True),
                       ("d", "2024-03-10", 0, False), ("e", "2023-01-01", 1, False)]
        make_db(self.db, self.photos)

    def test_rows_and_album(self):
        rows = verify.photo_rows(self.db)
        self.assertEqual(len(rows), 5)
        self.assertEqual({r["uuid"] for r in verify.photo_rows(self.db, "测试")}, {"a", "b", "c"})
        with self.assertRaises(LookupError):
            verify.photo_rows(self.db, "没有这个")
        self.assertEqual({a["title"]: a["count"] for a in verify.albums(self.db)}, {"测试": 3, "别的": 0})

    def test_what_the_library_does_not_show_is_not_counted(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE ZASSET SET ZVISIBILITYSTATE = 2 WHERE ZUUID IN ('d', 'e')")
        con.commit()
        con.close()
        self.assertEqual({r["uuid"] for r in verify.photo_rows(self.db)}, {"a", "b", "c", "e"})    # e is in 最近删除

    def test_count_in_album_and_range(self):
        allp, alb = verify.photo_rows(self.db), verify.photo_rows(self.db, "测试")
        r = verify.check_photos({"album": "测试", "from": "2024-03-01", "to": "2024-03-31"}, allp, None, alb)
        self.assertEqual(r["count"], 2)
        r = verify.check_photos({"from": "2024-03-01", "to": "2024-03-31"}, allp, None, None)
        self.assertEqual(r["count"], 3)

    def test_trashed(self):
        before = verify.photo_rows(self.db)
        spec = {"from": "2024-03-01", "to": "2024-03-31", "expect": "trashed"}
        after = [dict(r, trashed=r["uuid"] in ("a", "b", "d", "e")) for r in before]
        self.assertTrue(verify.check_photos(spec, after, before)["ok"])
        missing = [dict(r, trashed=r["uuid"] in ("a", "e")) for r in before]
        r = verify.check_photos(spec, missing, before)
        self.assertFalse(r["ok"])
        self.assertEqual(r["missing"], 2)
        extra = [dict(r, trashed=r["uuid"] in ("a", "b", "c", "d", "e")) for r in before]
        r = verify.check_photos(spec, extra, before)
        self.assertFalse(r["ok"])
        self.assertEqual(r["others"], 1)

    def test_exact_list_trashed(self):
        """The delete batch: exactly these assets in 最近删除, nothing else moved there."""
        before = verify.photo_rows(self.db)
        spec = {"uuids": ["a", "D"], "expect": "trashed"}               # uuids compare without case
        after = [dict(r, trashed=r["uuid"] in ("a", "d", "e")) for r in before]
        self.assertTrue(verify.check_photos(spec, after, before)["ok"])
        extra = [dict(r, trashed=r["uuid"] in ("a", "b", "d", "e")) for r in before]
        self.assertFalse(verify.check_photos(spec, extra, before)["ok"])
        r = verify.check_photos({"uuids": ["a", "zz"], "expect": "trashed"}, after, before)
        self.assertFalse(r["ok"])
        self.assertEqual(r["missing_from_library"], 1)

    def test_album_holds_exactly_the_list(self):
        alb = verify.photo_rows(self.db, "测试")
        self.assertTrue(verify.check_album({"uuids": ["a", "b", "c"]}, alb)["ok"])
        r = verify.check_album({"uuids": ["a", "b"]}, alb)
        self.assertEqual((r["ok"], r["extra"], r["missing"]), (False, 1, 0))
        r = verify.check_album({"uuids": ["a", "b", "c", "d"]}, alb)
        self.assertEqual((r["ok"], r["missing"]), (False, 1))
        f = self.db.parent / "batch.json"
        f.write_text('{"uuids": ["a", "b", "c"]}', encoding="utf-8")
        self.assertTrue(verify.check_album({"uuids": str(f)}, alb)["ok"])
        c = verify.Checker({"type": "album", "album": "测试", "uuids": str(f)}, None, "S", self.db.parent,
                           copy_db=lambda serial, dst: self.db)
        self.assertEqual(c.expected_count(), 3)
        self.assertTrue(c.run()["ok"])
        self.assertIn("没有", verify.Checker({"type": "album", "album": "待删除", "uuids": str(f)}, None, "S",
                                             self.db.parent, copy_db=lambda s, d: self.db).run()["why"])

    def test_asset_table(self):
        db = self.db.parent / "full.sqlite"
        con = sqlite3.connect(db)
        con.executescript("""
            CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZFILENAME TEXT, ZDIRECTORY TEXT, ZKIND INTEGER,
                ZDATECREATED REAL, ZADJUSTMENTTIMESTAMP REAL, ZAVALANCHEUUID TEXT, ZAVALANCHEPICKTYPE INTEGER,
                ZVISIBILITYSTATE INTEGER, ZTRASHEDSTATE INTEGER);
            CREATE TABLE ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, ZASSET INTEGER,
                ZORIGINALFILENAME TEXT, ZORIGINALFILESIZE INTEGER, ZTIMEZONEOFFSET INTEGER);
            INSERT INTO ZASSET VALUES (1, 'U1', 'IMG_0001.HEIC', 'DCIM/100APPLE', 0, 0, 10.0, NULL, NULL, 0, 0);
            INSERT INTO ZASSET VALUES (2, 'U2', 'X.MOV', 'DCIM/100APPLE', 1, 3600, NULL, 'B', 2, 2, 1);
            INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (1, 1, 'IMG_0001.HEIC', 1234, 28800);
        """)
        con.commit()
        con.close()
        rows = {r["uuid"]: r for r in verify.asset_table(db)}
        self.assertEqual(rows["U1"]["local"], dt.datetime(2001, 1, 1, 8))      # device time (UTC+8)
        self.assertEqual((rows["U1"]["size"], rows["U1"]["edited"], rows["U1"]["visible"]), (1234, True, True))
        self.assertEqual((rows["U2"]["name"], rows["U2"]["kind"], rows["U2"]["burst"]), ("X.MOV", 1, "B"))
        self.assertEqual((rows["U2"]["visible"], rows["U2"]["trashed"], rows["U2"]["size"]), (False, True, None))

    def test_kept(self):
        before = verify.photo_rows(self.db)
        spec = {"from": "2024-03-01", "to": "2024-03-31", "expect": "kept"}
        self.assertTrue(verify.check_photos(spec, before, before)["ok"])
        gone = [dict(r, trashed=r["uuid"] == "b" or r["trashed"]) for r in before]
        self.assertFalse(verify.check_photos(spec, gone, before)["ok"])


class Checks(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)

    def test_numbers_on_screen(self):
        items = [{"text": "已选择 928 项"}, {"text": "删除928个项目"}, {"text": "2024年3月"}]
        self.assertEqual(verify.numbers_on_screen(items), [928, 928])
        self.assertEqual(verify.numbers_on_screen([{"text": "选择照片"}]), [])
        self.assertEqual(verify.numbers_on_screen([{"text": "显示所选内容 (315)"}, {"text": "显示所选内容（928）"}]), [315, 928])

    def test_screen_count(self):
        phone = lambda c, a: {"ok": True, "result": [{"text": "已选择 12 项", "x": .5, "y": .05}]}  # noqa: E731
        self.assertTrue(verify.run_check({"type": "screen_count", "equals": 12}, phone, None, self.home)["ok"])
        self.assertFalse(verify.run_check({"type": "screen_count", "equals": 13}, phone, None, self.home)["ok"])

    def test_screen_count_from_photos(self):
        db_dir = self.home / "db"
        db_dir.mkdir()
        make_db(db_dir / "Photos.sqlite", [("a", "2024-03-01", 0, True), ("b", "2024-03-15", 0, True),
                                           ("c", "2024-04-02", 0, True)])
        phone = lambda c, a: {"ok": True, "result": [{"text": "已选择 2 项"}]}  # noqa: E731
        spec = {"type": "screen_count", "equals": {"photos": {"album": "测试", "from": "2024-03-01", "to": "2024-03-31"}}}
        ch = verify.Checker(spec, phone, "SERIAL", self.home, copy_db=lambda s, d: db_dir / "Photos.sqlite")
        self.assertEqual(ch.start()["in_range"], 2)
        self.assertEqual(ch.expected_count(), 2)
        self.assertTrue(ch.run()["ok"])

    def test_apps(self):
        phone = lambda c, a: {"ok": True, "result": ["微信", "设置"]}  # noqa: E731
        self.assertTrue(verify.run_check({"type": "apps", "has": ["微信"], "lacks": ["抖音"]}, phone, None, self.home)["ok"])
        r = verify.run_check({"type": "apps", "lacks": ["微信"]}, phone, None, self.home)
        self.assertFalse(r["ok"])
        self.assertEqual(r["still_there"], ["微信"])

    GN = ["搜索, 按钮", "_测试, 标题", "分设选项：排序、显示模式、选择, 按钮", "文件夹 测速A, 已选择", "按钮",
          "文稿 测速1", "文稿 别的"]

    def test_goodnotes(self):
        seen = []

        def phone(c, a, caps=self.GN, end="wrapped"):
            seen.append((c, a))
            return {"ok": True, "result": {"captions": caps, "walk_end": end} if c == "elements" else {"ax": "off"}}
        spec = {"type": "goodnotes", "folder": "_测试", "has": ["测速1", "文件夹 测速A"], "lacks": ["测速A2"]}
        r = verify.run_check(spec, phone, None, self.home)
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen, [("elements", ["--walk"]), ("ax-off", [])])
        self.assertEqual(r["rows"], 3)
        # the kind counts when written; a missing name and a name still there fail
        self.assertFalse(verify.run_check({**spec, "has": ["文件夹 测速1"]}, phone, None, self.home)["ok"])
        r = verify.run_check({**spec, "has": ["测速2"], "lacks": ["别的"]}, phone, None, self.home)
        self.assertFalse(r["ok"])
        self.assertEqual((r["missing"], r["still_there"]), (["测速2"], ["别的"]))
        # an unfinished walk: has can pass, lacks cannot be trusted
        part = lambda c, a: phone(c, a, end="stuck")  # noqa: E731
        self.assertTrue(verify.run_check({**spec, "lacks": []}, part, None, self.home)["ok"])
        self.assertFalse(verify.run_check(spec, part, None, self.home)["ok"])
        # another level on screen: not ok, and says to go into the folder when its row is right there
        top = lambda c, a: phone(c, a, caps=["文稿, 标题", "文件夹 _测试", "文件夹 21-127"])  # noqa: E731
        r = verify.run_check(spec, top, None, self.home)
        self.assertFalse(r["ok"])
        self.assertIn("点进去", r["why"])
        self.assertTrue(verify.run_check({"type": "goodnotes", "folder": "文稿", "has": ["文件夹 _测试"]}, top, None,
                                         self.home)["ok"])
        self.assertTrue(verify.run_check({"type": "goodnotes", "folder": "课程/_测试", "has": ["测速1"]}, phone, None,
                                         self.home)["ok"])
        # inside a notebook (no title) or the read failed
        self.assertFalse(verify.run_check(spec, lambda c, a: phone(c, a, caps=["Home, 按钮"]), None, self.home)["ok"])
        bad = lambda c, a: {"ok": False, "error": "timeout"}  # noqa: E731
        self.assertIn("timeout", verify.run_check(spec, bad, None, self.home)["why"])

    def test_no_check_and_broken_check(self):
        self.assertTrue(verify.run_check({}, None, None, self.home).get("unchecked"))
        r = verify.run_check({"type": "photos"}, None, None, self.home)
        self.assertFalse(r["ok"])
        self.assertIn("核对没做成", r["why"])


if __name__ == "__main__":
    unittest.main()
