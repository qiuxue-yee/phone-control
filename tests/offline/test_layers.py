"""The layering: phone_control is the library, study is an application built on it. Nothing in phone_control may import
study. Its modules are imported by their bare names (study/ is on sys.path there), so those count as well."""
import ast
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STUDY = {"study"} | {p.stem for p in (ROOT / "study").glob("*.py")} | {"graded", "studypdf"}


def imports(path):
    """(line, module) for every absolute import in PATH, wherever it stands, and import_module / __import__ of a literal."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.lineno, node.module
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("import_module", "__import__", "run_module") and isinstance(node.args[0].value, str):
                yield node.lineno, node.args[0].value


def upward(folder):
    """Every import of study in FOLDER, as "file:line module"."""
    return [f"{p.relative_to(folder).as_posix()}:{line} {name}" for p in sorted(folder.rglob("*.py"))
            for line, name in imports(p) if name.split(".")[0] in STUDY]


class Layers(unittest.TestCase):
    def test_the_library_does_not_know_study(self):
        self.assertEqual(upward(ROOT / "phone_control"), [])

    def test_study_uses_the_library(self):
        used = {name for p in (ROOT / "study").glob("*.py") for _, name in imports(p) if name.startswith("phone_control")}
        self.assertTrue(used)

    def test_an_upward_import_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ("import study.main", "def f():\n    from capture import Laser", "import importlib\nimportlib.import_module('study.pages')"):
                (Path(d) / "x.py").write_text(text, encoding="utf-8")
                self.assertEqual(len(upward(Path(d))), 1, text)
            (Path(d) / "x.py").write_text("from .stream import x\nimport json", encoding="utf-8")
            self.assertEqual(upward(Path(d)), [])


if __name__ == "__main__":
    unittest.main()
