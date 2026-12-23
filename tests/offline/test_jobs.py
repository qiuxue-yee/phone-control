"""phone_control.jobs: one background worker per folder, steered through control.json. No device, no network."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ["PHONE_OFFLINE"] = "1"

from phone_control import jobs  # noqa: E402

WORKER = '''
import json, sys
from pathlib import Path
from phone_control import jobs
d = Path(sys.argv[-1])
opts = json.loads(sys.stdin.read() or "{}")
log = jobs.Log(d)
state = jobs.State(d, phase="observing", word=opts.get("word"))
ctl = jobs.Control(d, lambda mode: (log.record(mode), state.update(phase=mode)))
ctl.stop.wait(30)
(d / "summary.md").write_text("done", encoding="utf8")
'''


def wait_for(check, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


class Jobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "jobs"
        self.script = Path(temp.name) / "worker.py"
        self.script.write_text(WORKER, encoding="utf8")

    def start(self, kind, serial=None, word="hi"):
        with jobs.locked(self.home):
            folder = jobs.new_folder(kind, self.home)
            proc = jobs.launch(kind, folder, [str(self.script)], {"word": word}, serial=serial, home=self.home)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return folder, proc

    def phase(self, folder):
        return (jobs.read(folder / "state.json", {}) or {}).get("phase")

    def test_start_pause_stop(self):
        folder, proc = self.start("study", serial="ABC")
        self.assertTrue(folder.name.startswith("study-"))
        self.assertTrue(wait_for(lambda: self.phase(folder) == "observing"), (folder / "error.txt").read_text())
        self.assertEqual(jobs.read(folder / "state.json")["word"], "hi")
        latest, alive = jobs.latest("study", self.home)
        self.assertEqual((latest, alive), (folder, True))
        jobs.set_mode(folder, "pause")
        self.assertTrue(wait_for(lambda: self.phase(folder) == "pause"))
        jobs.set_mode(folder, "run")
        self.assertTrue(wait_for(lambda: self.phase(folder) == "run"))
        jobs.set_mode(folder, "stop")
        proc.wait(15)
        self.assertEqual((folder / "summary.md").read_text(encoding="utf8"), "done")
        self.assertEqual(jobs.latest("study", self.home), (folder, False))
        text = jobs.report(folder)
        self.assertIn("done", text)
        self.assertIn("pause 1", text)

    def test_one_job_per_device(self):
        folder, proc = self.start("study", serial="ABC")
        self.assertTrue(wait_for(lambda: self.phase(folder) == "observing"))
        self.assertEqual(jobs.device_busy("abc", "agent", self.home), "study")
        self.assertEqual(jobs.device_busy(None, "agent", self.home), "study")      # unknown device: assume the same
        self.assertIsNone(jobs.device_busy("OTHER", "agent", self.home))
        self.assertIsNone(jobs.device_busy("ABC", "study", self.home))             # its own kind decides itself
        jobs.set_mode(folder, "stop")
        proc.wait(15)
        self.assertIsNone(jobs.device_busy("ABC", "agent", self.home))

    def test_two_jobs_of_one_kind_on_two_devices(self):
        a, pa = self.start("agent", serial="IPHONE-1")
        b, pb = self.start("agent", serial="IPAD-2")
        self.assertTrue(wait_for(lambda: self.phase(a) == "observing" and self.phase(b) == "observing"))
        self.assertEqual(jobs.for_device("agent", "IPHONE-1", self.home), (a, True))
        self.assertEqual(jobs.for_device("agent", "IPAD-2", self.home), (b, True))
        self.assertEqual(jobs.for_device("agent", "OTHER", self.home), (None, False))
        live = sorted((j["kind"], j["serial"]) for j in jobs.running(self.home))
        self.assertEqual(live, [("agent", "IPAD-2"), ("agent", "IPHONE-1")])     # each once
        jobs.set_mode(a, "stop")
        pa.wait(15)
        self.assertEqual(jobs.for_device("agent", "IPAD-2", self.home), (b, True))   # the other goes on
        jobs.set_mode(b, "stop")
        pb.wait(15)

    def test_prune_only_old_folders(self):
        self.home.mkdir(parents=True)
        old, new = self.home / "study-old", self.home / "agent-new"
        old.mkdir()
        new.mkdir()
        (self.home / "latest-study.json").write_text("{}")
        past = time.time() - (jobs.KEEP_DAYS + 1) * 86400
        os.utime(old, (past, past))
        self.assertEqual(jobs.prune(self.home), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue((self.home / "latest-study.json").exists())

    def test_report_without_folder(self):
        self.assertEqual(jobs.report(None), "暂无记录")


if __name__ == "__main__":
    unittest.main()
