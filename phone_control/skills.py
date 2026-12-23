"""`phone skills sync|check`: the /phone and /study skills have ONE source, the templates in skill/phone and skill/study.

    phone skills sync     fill in this folder's paths and write both skills to Claude (~/.claude/skills) and Codex
                          (~/.agents/skills, the user folder Codex reads). A copy whose text differs goes to the
                          Recycle Bin first; prints which copies changed. Touches only the `phone` and `study` folders.
    phone skills check    fill the templates again and compare each installed copy word for word (line endings
                          ignored); lists which copy differs and on which lines. Exit 1 on a difference, 0 when
                          all match. A missing copy is only noted (another PC may not have one).

skill/global.md is the user's general preferences (plans, communication, looks). sync writes it as Claude's
~/.claude/CLAUDE.md and Codex's ~/.codex/AGENTS.md, so every conversation reads it; check compares those too.

Placeholders: PHONE_DIR (Git Bash path of this folder, /d/...), {{STUDY_ROOT}} (Windows path of study\\) and
{{DOCS}} (Windows path of docs\\使用说明.md). Edit only the templates, then run `phone skills sync`; also after
moving the project folder. `phone test` runs the check.
"""
from __future__ import annotations

import difflib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "skill"
NAMES = ("phone", "study")
GLOBAL = SOURCE / "global.md"


def homes() -> dict[str, Path]:
    """Where each app reads user skills. Codex: $HOME/.agents/skills (its docs and its own session logs, 12-20);
    ~/.codex/skills is its older folder with other skills and .system, never touched here."""
    home = Path(os.environ.get("PHONE_SKILLS_HOME") or Path.home())
    return {"claude": home / ".claude" / "skills", "codex": home / ".agents" / "skills"}


def global_files() -> dict[str, Path]:
    """Where each app reads the user's always-on instructions."""
    home = Path(os.environ.get("PHONE_SKILLS_HOME") or Path.home())
    return {"claude": home / ".claude" / "CLAUDE.md", "codex": home / ".codex" / "AGENTS.md"}


def wanted(targets: dict[str, Path] | None, globals_: dict[str, Path] | None) -> list[tuple[Path, str]]:
    """(installed path, filled text) for every copy. Explicit targets without globals_ leave the global files out."""
    if globals_ is None:
        globals_ = global_files() if targets is None else {}
    targets = targets or homes()
    out = [(base / name / rel, text) for base in targets.values() for name, files in rendered().items()
           for rel, text in files.items()]
    if GLOBAL.exists():
        text = fill(GLOBAL.read_text(encoding="utf-8"))
        out += [(path, text) for path in globals_.values()]
    return out


def fill(text: str, root: Path = ROOT) -> str:
    root = Path(root)
    bash = "/" + str(root)[0].lower() + str(root)[2:].replace("\\", "/")
    docs = root / "docs" / "使用说明.md"
    return (text.replace("PHONE_DIR", bash).replace("{{STUDY_ROOT}}", str(root / "study"))
            .replace("{{DOCS}}", str(docs)))


def rendered(root: Path = ROOT) -> dict[str, dict[str, str]]:
    """{skill: {relative path: filled text}} for every file of each template folder."""
    out: dict[str, dict[str, str]] = {}
    for name in NAMES:
        files = {}
        for p in sorted((SOURCE / name).rglob("*")):
            if p.is_file():
                files[p.relative_to(SOURCE / name).as_posix()] = fill(p.read_text(encoding="utf-8"), root)
        out[name] = files
    return out


def _norm(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def check(targets: dict[str, Path] | None = None, globals_: dict[str, Path] | None = None) -> dict:
    diffs, missing, same = [], [], 0
    for dest, text in wanted(targets, globals_):
        if not dest.exists():
            missing.append(str(dest)); continue
        a, b = _norm(text), _norm(dest.read_text(encoding="utf-8"))
        if a == b:
            same += 1; continue
        lines = sorted({i + 1 for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes()
                        if tag != "equal" for i in range(i1, max(i2, i1 + 1))})
        diffs.append({"copy": str(dest), "template_lines": lines[:20]})
    return {"ok": not diffs, "same": same, "differs": diffs, "missing": missing}


def sync(targets: dict[str, Path] | None = None, globals_: dict[str, Path] | None = None) -> dict:
    from .service.client import recycle
    changed, kept = [], 0
    for dest, text in wanted(targets, globals_):
        if dest.exists():
            if _norm(dest.read_text(encoding="utf-8")) == _norm(text):
                kept += 1; continue
            if dest.stat().st_size:
                recycle([dest])                      # the old copy goes to the Recycle Bin, never deleted
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(text.encode("utf-8"))
        changed.append(str(dest))
    return {"ok": True, "changed": changed, "unchanged": kept}


def cli(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sub = argv[0] if argv else "help"
    if sub == "sync":
        r = sync()
        print(json.dumps(r, ensure_ascii=False, indent=1))
        print(f"改了 {len(r['changed'])} 份，{r['unchanged']} 份本来就一样")
        return 0
    if sub == "check":
        r = check()
        print(json.dumps(r, ensure_ascii=False, indent=1))
        if r["missing"]:
            print(f"提示：{len(r['missing'])} 份没装（这台电脑没有就不算错）；要装就跑 phone skills sync")
        print("技能和模板一致" if r["ok"] else "技能走样了：只改 skill/ 里的模板，然后跑 phone skills sync")
        return 0 if r["ok"] else 1
    print(__doc__.strip())
    return 0 if sub in ("help", "-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
