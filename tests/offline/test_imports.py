"""Every entry script and module imports: compiling alone misses an import of a deleted file (undo.py importing
delegate.py after it was removed). Importing runs no command: each script keeps its work behind main()."""
import importlib
import pkgutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

SCRIPTS = ["phone", "phonec"]


class Imports(unittest.TestCase):
    def test_entry_scripts(self):
        for name in SCRIPTS:
            with self.subTest(name):
                importlib.import_module(name)

    def test_every_phone_control_module(self):
        import phone_control
        for mod in pkgutil.walk_packages(phone_control.__path__, "phone_control."):
            if mod.name.endswith("__main__"):
                continue
            with self.subTest(mod.name):
                importlib.import_module(mod.name)


if __name__ == "__main__":
    unittest.main()
