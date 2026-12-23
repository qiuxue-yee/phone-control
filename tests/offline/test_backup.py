"""phone backup on a stand-in device (no real device): only new files are copied, every copy is checked by size
and SHA-1, a second run copies nothing, a stop half-way resumes, the device is never written, and --verify
reports 0 mismatches only when every device file has a correct copy."""
import asyncio
import csv
import datetime as dt
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from phone_control import backup  # noqa: E402


class FakeAFC:
    """DCIM in memory. Write / delete methods exist (as on the real service) but must never be reached."""

    def __init__(self, files: dict[str, bytes], when: dict[str, dt.datetime], fail_after: int = 0):
        self.files, self.when = files, when
        self.handles: dict[int, list] = {}
        self.fail_after, self.reads = fail_after, 0
        self.writes = 0

    async def listdir(self, path):
        parts = path.strip("/").split("/")
        names = {p.split("/")[len(parts)] for p in self.files if p.split("/")[:len(parts)] == parts}
        return [".", ".."] + sorted(names) + ([".MISC"] if path == "DCIM" else [])

    async def stat(self, path):
        if path in self.files:
            return {"st_size": len(self.files[path]), "st_ifmt": "S_IFREG", "st_birthtime": self.when[path]}
        return {"st_size": 0, "st_ifmt": "S_IFDIR"}

    async def fopen(self, path, mode="r"):
        if mode != "r":
            self.writes += 1
        h = len(self.handles) + 1
        self.handles[h] = [path, 0]
        return h

    async def fread(self, h, size):
        self.reads += 1
        if self.fail_after and self.reads > self.fail_after:
            raise ConnectionError("cable out")
        path, pos = self.handles[h]
        data = self.files[path][pos:pos + size]
        self.handles[h][1] = pos + len(data)
        return data

    async def fclose(self, h):
        self.handles.pop(h, None)

    async def rm(self, path):
        self.writes += 1

    async def rename(self, a, b):
        self.writes += 1


def sha(b):
    return hashlib.sha1(b).hexdigest().upper()


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "iPhone"
        self.man = Path(self.tmp.name) / "manifest.csv"
        old = b"old photo" * 100
        self.files = {"DCIM/100APPLE/IMG_0001.HEIC": old,
                      "DCIM/113APPLE/IMG_3711.HEIC": b"new heic" * 5000,
                      "DCIM/113APPLE/IMG_3713.MOV": os.urandom(backup.CHUNK + 12345),
                      "DCIM/113APPLE/IMG_0001.HEIC": b"same name, other photo"}
        self.when = {k: dt.datetime(2026, 12, 19, 13, 0) for k in self.files}
        self.when["DCIM/100APPLE/IMG_0001.HEIC"] = dt.datetime(2023, 6, 1)
        # the manifest already has the 2023 photo (as the old MTP backup wrote it: other folder name, BOM)
        (self.dest / "2023" / "06").mkdir(parents=True)
        (self.dest / "2023" / "06" / "IMG_0001.HEIC").write_bytes(old)
        with open(self.man, "w", encoding="utf-8-sig", newline="") as f:
            f.write("Folder,Name,Size,RelativePath,SHA1\r\n")
            f.write(f"202306_a,IMG_0001.HEIC,{len(old)},2023\\06\\IMG_0001.HEIC,{sha(old)}")    # no final newline

    def tearDown(self):
        self.tmp.cleanup()

    def run_(self, afc, **kw):
        return asyncio.run(backup.run_backup(afc, self.dest, self.man, **kw))

    def test_dry_run_copies_nothing(self):
        afc = FakeAFC(self.files, self.when)
        out = self.run_(afc, dry_run=True)
        self.assertEqual(out["device_files"], 4)
        self.assertEqual(out["already_backed_up"], 1)
        self.assertEqual(out["to_copy"]["files"], 3)
        self.assertFalse((self.dest / "2026").exists())
        self.assertEqual(len(backup.read_manifest(self.man)), 1)
        self.assertEqual(afc.writes, 0)

    def test_copy_verify_and_rerun(self):
        afc = FakeAFC(self.files, self.when)
        out = self.run_(afc)
        self.assertEqual(out["copied"], 3, out)
        self.assertEqual(out["failed"], [])
        rows = backup.read_manifest(self.man)
        self.assertEqual(len(rows), 4)
        by_rel = {r["RelativePath"]: r for r in rows}
        # same name as an archived file in another month: its own folder, no clash
        self.assertIn("2026\\12\\IMG_0001.HEIC", by_rel)
        for rel, r in by_rel.items():
            p = self.dest / rel.replace("\\", os.sep)
            self.assertEqual(p.stat().st_size, int(r["Size"]))
            self.assertEqual(backup.sha1_file(p), r["SHA1"])
        mov = by_rel["2026\\12\\IMG_3713.MOV"]
        self.assertEqual(mov["SHA1"], sha(self.files["DCIM/113APPLE/IMG_3713.MOV"]))
        self.assertEqual(mov["Folder"], "113APPLE")
        self.assertFalse((self.dest / backup.INCOMING).exists())
        again = self.run_(FakeAFC(self.files, self.when))
        self.assertEqual(again["copied"], 0)
        self.assertEqual(again["already_backed_up"], 4)
        ver = asyncio.run(backup.run_verify(FakeAFC(self.files, self.when), self.dest, self.man, rehash=True))
        self.assertEqual(ver["mismatches"], 0, ver)
        self.assertEqual(afc.writes, 0)

    def test_name_clash_in_same_month(self):
        (self.dest / "2026" / "12").mkdir(parents=True)
        (self.dest / "2026" / "12" / "IMG_3711.HEIC").write_bytes(b"something else")
        self.run_(FakeAFC(self.files, self.when))
        rels = {r["RelativePath"] for r in backup.read_manifest(self.man)}
        self.assertIn("2026\\12\\IMG_3711~2.HEIC", rels)
        self.assertEqual((self.dest / "2026" / "12" / "IMG_3711.HEIC").read_bytes(), b"something else")

    def test_stop_half_way_then_resume(self):
        afc = FakeAFC(self.files, self.when, fail_after=3)
        out = self.run_(afc)
        self.assertTrue(out["failed"])
        n_after_stop = len(backup.read_manifest(self.man))
        for r in backup.read_manifest(self.man):                    # nothing half-written is in the manifest
            p = self.dest / r["RelativePath"].replace("\\", os.sep)
            self.assertEqual(backup.sha1_file(p), r["SHA1"])
        out2 = self.run_(FakeAFC(self.files, self.when))
        self.assertEqual(out2["copied"], 4 - n_after_stop)
        ver = asyncio.run(backup.run_verify(FakeAFC(self.files, self.when), self.dest, self.man))
        self.assertEqual(ver["mismatches"], 0)

    def test_verify_finds_missing_and_damaged(self):
        self.run_(FakeAFC(self.files, self.when))
        (self.dest / "2026" / "12" / "IMG_3711.HEIC").write_bytes(b"x")
        self.files["DCIM/113APPLE/IMG_3714.PNG"] = b"taken after the backup"
        self.when["DCIM/113APPLE/IMG_3714.PNG"] = dt.datetime(2026, 12, 19, 15)
        ver = asyncio.run(backup.run_verify(FakeAFC(self.files, self.when), self.dest, self.man))
        self.assertEqual(ver["not_backed_up"], 1)
        self.assertEqual(ver["bad_copies"], 1)
        self.assertEqual(ver["mismatches"], 2)

    def test_device_is_read_only(self):
        ro = backup.ReadOnlyAFC(FakeAFC(self.files, self.when))
        for name in ("rm", "rename", "set_file_contents", "makedirs", "fwrite"):
            with self.assertRaises(PermissionError):
                getattr(ro, name)
        with self.assertRaises(PermissionError):
            asyncio.run(ro.fopen("DCIM/100APPLE/IMG_0001.HEIC", "w"))

    def test_same_content_under_another_name(self):
        """The old import kept WYGY5845.JPG; AFC shows IMG_0345.JPG: recognised by SHA-1, not copied again."""
        data = b"wechat save" * 300
        (self.dest / "2023" / "07").mkdir(parents=True)
        (self.dest / "2023" / "07" / "WYGY5845.JPG").write_bytes(data)
        backup.append_manifest(self.man, {"Folder": "202307_a", "Name": "WYGY5845.JPG", "Size": str(len(data)),
                                          "RelativePath": "2023\\07\\WYGY5845.JPG", "SHA1": sha(data)})
        files = {"DCIM/100APPLE/IMG_0345.JPG": data,                      # same bytes, other name
                 "DCIM/100APPLE/IMG_0346.JPG": b"x" * len(data)}          # same size, other bytes
        when = {k: dt.datetime(2023, 7, 24) for k in files}
        out = self.run_(FakeAFC(files, when), dry_run=True)
        self.assertEqual(out["same_content_other_name"], 1)
        self.assertEqual(out["to_copy"]["files"], 1)
        out = self.run_(FakeAFC(files, when))
        self.assertEqual(out["copied"], 1)
        ver = asyncio.run(backup.run_verify(FakeAFC(files, when), self.dest, self.man, rehash=True))
        self.assertEqual(ver["mismatches"], 0, ver)
        self.assertEqual(ver["same_content_other_name"], 1)

    def test_not_enough_space(self):
        from unittest import mock
        with mock.patch("shutil.disk_usage", lambda p: type("U", (), {"free": 10})()):
            out = self.run_(FakeAFC(self.files, self.when))
        self.assertIn("not enough free space", out["error"])
        self.assertEqual(len(backup.read_manifest(self.man)), 1)


if __name__ == "__main__":
    unittest.main()
