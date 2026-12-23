"""What went wrong while studying, kept until it is time to review: every problem circled on the iPad, and every one that
lost points in a graded paper. Nothing here is asked of the user; it is written along the way.

    phone study review [21-259 | part of a notebook's name] [--since 2027-02-01] [--spec FILE.json]

prints the problems by notebook and number: how often each was circled, what it lost and why. With --spec it also
writes them as a spec for the study kit (check it, add similar problems, build), answers paired where they are known.

Kept in study/runs/review/ (only on this PC): log.jsonl, one line per circle or lost task; pdf/<id>.pdf, a copy of each
paper, since the notebook may be changed or deleted by then; pictures/<id>-N.png for circles whose problem was not
recognized.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from paper import RUNS, named  # noqa: E402

HOME = RUNS / "review"


def _write(home: Path, lines: list[dict]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    with (home / "log.jsonl").open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in lines)


def read(home: Path = HOME) -> list[dict]:
    out = []
    try:
        text = (Path(home) / "log.jsonl").read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                                       # a line cut short by a power cut costs only itself
    return out


def keep(pdf: Path, home: Path) -> str:
    """Copy a paper in, once; returns its id (the same one pages.py uses)."""
    data = Path(pdf).read_bytes()
    id_ = hashlib.sha1(data).hexdigest()[:16]
    target = home / "pdf" / f"{id_}.pdf"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return id_


def asked(ident: str, circled, packet: Path, home: Path = HOME) -> None:
    """A circle. CIRCLED: (Paper, what Paper.under() says), or None when the problem was not recognized."""
    line = {"kind": "asked", "at": datetime.now().isoformat(timespec="seconds"), "id": ident}
    paper, on = circled or (None, {"problems": []})
    if on["problems"] and on["sure"]:
        id_ = keep(paper.path, home)
        _write(home, [{**line, "book": paper.name, "from": paper.source, "pdf": id_, "problem": p["name"],
                       "part": on["part"], "cuts": p["cuts"]} for p in on["problems"]])
        return
    (home / "pictures").mkdir(parents=True, exist_ok=True)
    for n, pic in enumerate(sorted(Path(packet).glob("study*.png")), 1):
        shutil.copyfile(pic, home / "pictures" / f"{ident}-{n}.png")
    _write(home, [{**line, "book": paper.name if paper else None, "from": paper.source if paper else ""}])


def lost(out: Path, meta: dict, rows: dict, home: Path) -> int:
    """The tasks of a graded paper that did not get full marks. Reporting the same answers again replaces them."""
    sub = next(m["sha256"] for n, m in meta["materials"].items() if n.startswith("submission"))
    ids, lines = {}, []
    solution = keep(out / "solution.pdf", home) if (out / "solution.pdf").exists() else None
    for k, t in meta["tasks"].items():
        score, points = rows[k]["score"], t["points"]
        if score is None or t["bonus"] or (score == "对" if points is None else score >= points):
            continue
        if t["paper"] not in ids:
            ids[t["paper"]] = keep(out / t["paper"], home)
        lines.append({"kind": "lost", "at": datetime.now().isoformat(timespec="seconds"), "id": sub, "book": meta["title"],
                      "from": meta.get("from", ""), "course": meta.get("course"), "pdf": ids[t["paper"]], "problem": t["problem"],
                      "part": k, "cuts": t["context"] + t["regions"], "solution": solution, "score": score, "points": points,
                      "reason": rows[k]["reason"], "fix": rows[k]["fix"]})
    _write(home, [{"kind": "graded", "id": sub}, *lines])
    return len(lines)


# ---------------------------------------------------------------- reviewing
def wanted(line: dict, what: str | None) -> bool:
    """WHAT: a course number, found in the course folder, the notebook's folders or its name ("21-241", "21241", also
    the "15241" somebody typed), or part of the name."""
    if not what:
        return True
    where = " ".join(str(line.get(k) or "") for k in ("course", "from", "book"))
    course = re.fullmatch(r"(?:\d{2}-?)?(\d{3})", what)
    if course:
        return bool(re.search(rf"(?<!\d)(?:\d{{2}}-?)?{course[1]}(?!\d)", where))
    return what.casefold() in where.casefold()


def order(name: str) -> list:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.findall(r"\d+|\D+", name)]


def gather(home: Path = HOME, what: str | None = None, since: str | None = None) -> tuple[list[dict], list[dict]]:
    """(problems, circles nobody could place): each problem once, by notebook and number."""
    lines = read(home)
    last = {x["id"]: n for n, x in enumerate(lines) if x["kind"] == "graded"}      # a paper reported again: only the last
    lines = [x for n, x in enumerate(lines) if x["kind"] != "graded" and not (x["kind"] == "lost" and n < last.get(x["id"], 0))]
    lines = [x for x in lines if wanted(x, what) or not x.get("book")]
    lines = [x for x in lines if not since or x["at"] >= since]
    found: dict[tuple, dict] = {}
    for x in lines:
        if not x.get("problem"):
            continue
        p = found.setdefault((x["pdf"], x["problem"]), {"book": x["book"], "problem": x["problem"], "pdf": x["pdf"],
                                                         "from": x["from"], "asked": 0, "parts": [], "lost": [], "cuts": []})
        p["cuts"] += [c for c in x["cuts"] if c not in p["cuts"]] if x["kind"] == "lost" or not p["cuts"] else []
        if x["part"] and x["part"] != x["problem"] and x["part"] not in p["parts"]:
            p["parts"].append(x["part"])
        if x["kind"] == "asked":
            p["asked"] += 1
        else:
            p["lost"].append(x)
            p["solution"] = x["solution"] or p.get("solution")
    for p in found.values():
        p["must"] = p["asked"] > 1 or bool(p["asked"] and p["lost"])       # asked again, or asked and still wrong
    return (sorted(found.values(), key=lambda p: (order(p["book"]), order(p["problem"]))),
            [x for x in lines if not x.get("problem")])


def table(problems: list[dict], unplaced: list[dict], home: Path = HOME) -> str:
    if not problems and not unplaced:
        return "还没有记录：画圈问过的题、批改丢分的题会自动记在这里"
    rows = ["| 本子 | 题 | 问过 | 丢分 | 错在哪 |", "|---|---|---|---|---|"]
    cell = lambda s: re.sub(r"\s+", " ", s).replace("|", "\\|")
    for p in problems:
        marks = "、".join(f"{x['part']} {x['score']}" + (f"/{x['points']}" if x["points"] is not None else "") for x in p["lost"])
        why = "；".join(dict.fromkeys(cell(x["reason"]).rstrip("。；") for x in p["lost"]))
        rows.append(f"| {cell(p['book'])} | {p['problem']}{' ★' if p['must'] else ''} | {p['asked'] or ''} | {marks} | {why} |")
    if unplaced:
        rows += ["", f"没认出题号的圈 {len(unplaced)} 个，要看图：" + "、".join(
            str(home / "pictures" / f"{x['id']}-1.png") for x in unplaced)]
    return "\n".join(rows)


def spec(problems: list[dict], home: Path = HOME, course: Path | None = None) -> dict:
    """The problems as a study kit spec, one section per notebook. The kit cuts them as it does for any book; one its
    list does not have is cut where it was when it was circled or graded."""
    sys.path[:0] = [p for p in (str(ROOT / "kit"),) if p not in sys.path]
    from studypdf import draft

    plain = lambda s: re.sub(r"\bQ(?=\d)", "", s)
    sections = []
    for pdf in dict.fromkeys(p["pdf"] for p in problems):
        mine = [p for p in problems if p["pdf"] == pdf]
        book, file = mine[0]["book"], home / "pdf" / f"{pdf}.pdf"
        kept = next((home / "pdf" / f"{p['solution']}.pdf" for p in mine if p.get("solution")), None)
        if not kept and course and course.is_dir():
            files = named(course / f"{book}.pdf", course, answers=True)
            kept = files[0] if len(files) == 1 else None
        made = draft(str(file), str(kept) if kept else None, book)["sections"][0]
        have = {plain(i["label"].removeprefix(book + " ")): i for i in made["items"]}
        items = []
        for p in mine:
            item = have.get(plain(p["problem"])) or {
                "label": f"{book} Q{p['problem']}", "pdf": str(file),
                "subs": [{"parts": [{"page": n, "y": [a, b]} for n, a, b in p["cuts"]], "space": "6cm"}],
                "why": ["按画圈或批改时的位置切的，看一眼图"]}
            item.setdefault("answer", "missing")
            if re.search(r"\bQ\d", p["problem"]):          # a book made by the kit: its problems carry their full names
                item["label"] = p["problem"]
            items.append({**item, **({"must": True} if p["must"] else {})})
        sections.append({"title": book, "items": items})
    return {"title": "Review", "output": "review.pdf", "answers": "review-answers.pdf", "sections": sections}


def cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="study review", description="问过的题和批改丢分的题")
    parser.add_argument("what", nargs="?", help="课号（21-259）或本子名字的一部分，不写就是全部")
    parser.add_argument("--since", help="从哪天起，写 2027-02-01")
    parser.add_argument("--spec", type=Path, help="把这些题写成练习本的 spec，给 kit check / build 用")
    args = parser.parse_args(argv)
    problems, unplaced = gather(HOME, args.what, args.since)
    print(table(problems, unplaced))
    if args.spec and problems:
        folder = Path.home() / "Desktop" / (args.what or "-")
        args.spec.parent.mkdir(parents=True, exist_ok=True)
        args.spec.write_text(json.dumps(spec(problems, HOME, folder), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n已写 {args.spec}")
    return 0
