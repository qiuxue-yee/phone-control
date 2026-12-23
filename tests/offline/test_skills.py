"""`phone skills`: one template per skill, filled paths, drift found line by line, missing copies only noted."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from phone_control import skills


class SkillsTest(unittest.TestCase):
    def test_fill(self):
        t = skills.fill("PHONE_DIR/phone {{STUDY_ROOT}} {{DOCS}}", Path(r"D:\a\b"))
        self.assertEqual(t, r"/d/a/b/phone D:\a\b\study D:\a\b\docs\使用说明.md")

    def test_templates(self):
        r = skills.rendered()
        self.assertEqual(sorted(r), ["phone", "study"])
        for name, files in r.items():
            self.assertIn("SKILL.md", files)
            self.assertIn("agents/openai.yaml", files)
            self.assertIn("allow_implicit_invocation: false", files["agents/openai.yaml"])
            self.assertNotIn("PHONE_DIR", files["SKILL.md"])
            self.assertNotIn("{{", files["SKILL.md"])
        self.assertIn("allowed-tools: Bash(/", r["phone"]["SKILL.md"])

    def test_sync_then_drift(self):
        with tempfile.TemporaryDirectory() as d:
            targets = {"claude": Path(d) / "c", "codex": Path(d) / "x"}
            n = 2 * sum(len(files) for files in skills.rendered().values())
            r = skills.check(targets)
            self.assertTrue(r["ok"])                          # nothing installed: only noted
            self.assertEqual(len(r["missing"]), n)
            self.assertEqual(len(skills.sync(targets)["changed"]), n)
            r = skills.check(targets)
            self.assertTrue(r["ok"]); self.assertEqual(r["same"], n)
            p = targets["codex"] / "phone" / "SKILL.md"
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))   # line endings do not count
            self.assertTrue(skills.check(targets)["ok"])
            lines = p.read_text(encoding="utf-8").splitlines()
            lines[2] = "description: hand edited"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            r = skills.check(targets)
            self.assertFalse(r["ok"])
            self.assertEqual(r["differs"], [{"copy": str(p), "template_lines": [3]}])
            self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ["c", "x"])   # only its own folders

    def test_global_preferences(self):
        with tempfile.TemporaryDirectory() as d:
            targets = {"claude": Path(d) / "c" / "skills"}
            glob = {"claude": Path(d) / "c" / "CLAUDE.md", "codex": Path(d) / "x" / "AGENTS.md"}
            glob["codex"].parent.mkdir(); glob["codex"].write_text("")          # an empty file is just filled in
            own = Path(d) / "global.md"; own.write_text("# 审美\n", encoding="utf-8")   # the real one is not public
            patch = mock.patch.object(skills, "GLOBAL", own); patch.start(); self.addCleanup(patch.stop)
            skills.sync(targets, glob)
            self.assertIn("审美", glob["claude"].read_text(encoding="utf-8"))
            self.assertEqual(glob["claude"].read_text(encoding="utf-8"), glob["codex"].read_text(encoding="utf-8"))
            self.assertTrue(skills.check(targets, glob)["ok"])
            glob["codex"].write_text("hand edited\n", encoding="utf-8")
            self.assertEqual([x["copy"] for x in skills.check(targets, glob)["differs"]], [str(glob["codex"])])


if __name__ == "__main__":
    unittest.main()
