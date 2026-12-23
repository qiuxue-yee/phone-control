"""PDF pages as pictures, and a paper's problem list (outline.py) as things to grade or to send: where each one is on
the pages, the shared stem above it, the pages it refers to."""

import re
from pathlib import Path

from PIL import Image

import outline

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
ANSWER_NAME = re.compile(r"sol|soln|sols|solns|solution|solutions|ans|answer|answers|key")       # words in a file's name
PROBLEM_NAMES = {"problem", "problems", "question", "questions", "worksheet", "handout"}


def render(page, scale=2, box=None):
    import pymupdf as pdf

    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=box, colorspace=pdf.csRGB)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def read(path):
    import pymupdf as pdf

    path = Path(path).resolve()
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"不是 PDF：{path.name}")
    doc = pdf.open(path)
    if not doc.is_pdf or doc.needs_pass or doc.is_repaired or not len(doc):
        raise ValueError(f"文件加密、不完整或损坏，请重新导出 {path.name}")
    return doc


# ---------------------------------------------------------------- files of a course that belong together
def course_folder(path) -> Path | None:
    """The course folder a file belongs to: a folder above it holding course.md or named by a course number, else the
    one on the Desktop named after the course number in its path ("21-241", "21241"). Never one inside the Goodnotes
    backup, which is only read."""
    path = Path(path)
    for d in path.parents:
        if "GoodNotes" not in d.parts and ((d / "course.md").exists() or re.fullmatch(r"\d{2}-\d{3}", d.name)):
            return d
    for part in reversed(path.parts):
        for a, b in re.findall(r"(?<!\d)(\d{2})-?(\d{3})(?!\d)", part):
            if (Path.home() / "Desktop" / f"{a}-{b}").is_dir():
                return Path.home() / "Desktop" / f"{a}-{b}"
    return None


def named(path, root, answers: bool) -> list[Path]:
    """PDFs under ROOT with the same name as PATH, in whatever folder: its answers ("HW 01.pdf" -> "HW 01 -
    Solutions.pdf") or its problems. The same name in several places (another semester's): only the nearest to PATH."""
    path, root = Path(path), Path(root)
    words = lambda name: [w.lstrip("0") or "0" for w in re.findall(r"[a-z]+|\d+", name.lower())]
    core = lambda name: "".join(w for w in words(name) if not ANSWER_NAME.fullmatch(w) and w not in PROBLEM_NAMES)
    is_answer = lambda f: any(ANSWER_NAME.fullmatch(w) for w in words(f.stem) + words(f.parent.name))
    found = [f for f in root.rglob("*.pdf") if f != path and core(f.stem) == core(path.stem)
             and is_answer(f) == answers and "output" not in f.relative_to(root).parts]
    shared = lambda f: sum(a == b for a, b in zip(f.parts, path.parts))
    near = max(map(shared, found), default=0)
    return sorted(f for f in found if shared(f) == near)


def in_order(mine: list[dict], theirs: list[dict], size) -> bool:
    """Are THEIRS the same problems as MINE one after the other, though the numbers differ? Sixteen problems numbered
    through, answered by four old exams that each begin at 1: as many of them, and (nearly) all with as many parts,
    which SIZE counts."""
    sections = lambda ps: len({p.get("section", "") for p in ps})
    return (len(mine) == len(theirs) > 2 and (sections(mine) == 1) != (sections(theirs) == 1)
            and sum(size(a) == size(b) for a, b in zip(mine, theirs)) >= .8 * len(mine)
            and len({size(p) for p in mine}) > 1)          # all alike would prove nothing


# ---------------------------------------------------------------- a problem list with its places
def printed(doc) -> dict[int, int]:
    """Printed page number -> page of the file ("Page 6/34" on page 7: a cover without a number)."""
    offsets = []
    for n, page in enumerate(doc, 1):
        h = page.rect.height
        for line in ([] if outline.needs_ocr(page) else outline.page_lines(page)):
            if .12 * h < line.top < .88 * h:
                continue
            hit = re.search(r"\bpage\s+(\d+)\b", line.text, re.I) or re.fullmatch(r"[-–\s]*(\d{1,3})[-–\s]*", line.text)
            if hit:
                offsets.append(n - int(hit[1]))
                break
    usual = max(set(offsets), key=offsets.count, default=0)
    if offsets.count(usual) < max(2, len(offsets) * .7):
        usual = 0
    return {n - usual: n for n in range(1, len(doc) + 1)}


def spans(start, end, body, heights) -> list[list]:
    """[[page, top, bottom], ...] from START to END, without the stretches that hold only a running head."""
    out = []
    for n in range(start[0], end[0] + 1):
        top = start[1] if n == start[0] else 0
        bottom = min(end[1], heights[n]) if n == end[0] else heights[n]
        if n == start[0] or any(top <= line.top < bottom - 2 and not outline.PAGE_MARK.search(line.text)
                                for line in body.get(n, [])):
            if bottom - top > 6:
                out.append([n, round(top, 1), round(bottom, 1)])
    return out


def part_name(problem, part=None) -> str:
    """What a problem or one of its parts is called: "3", "3(b)", "3.2", "2.4", "Part II 1(a)"."""
    head = f"{problem['section']} " if problem.get("section") else ""
    if part is None:
        return head + problem["q"]
    if re.search(r"\d", part):
        return head + (part if "." in part or "-" in part else f"{problem['q']}.{part}")
    return f"{head}{problem['q']}({part})"


def tasks(doc, found) -> dict[str, dict]:
    """What to grade one by one, in order: every part that has its own points (or every part, in a paper without
    points), else the whole problem. {"1(b)": {"problem", "points", "bonus", "regions", "context", "refs", "why"}}:
    regions and context (the shared stem) are [page, top, bottom]; refs are the pages it sends you to."""
    out = {}
    body, heights = outline.read(doc)
    pages = printed(doc)
    if found["problems"]:                                  # the answer to the last one goes on below its text
        n, low = found["problems"][-1]["end"]
        if not any(line.top > low and not outline.PAGE_MARK.search(line.text) for line in body.get(n, [])):
            found["problems"][-1]["end"] = [n, heights[n]]
    scored = any(p.get("points") or any(x.get("points") for x in p["parts"]) for p in found["problems"])
    for p in found["problems"]:
        name = part_name(p)
        parts = [dict(x) for x in p["parts"]]
        unknown = [x for x in parts if x.get("points") is None]
        if len(unknown) == 1 and p.get("points"):          # the one part without points has what is left
            left = p["points"] - sum(x["points"] for x in parts if x is not unknown[0] and not x.get("bonus"))
            if left > 0:
                unknown.pop()["points"] = left
        if scored and unknown:
            parts = []
        rows = [(x, x["start"], y["start"] if y else p["end"]) for x, y in zip(parts, parts[1:] + [None])]
        for x, start, end in rows or [(p, p["start"], p["end"])]:
            key = name if x is p else part_name(p, x["q"])
            while key in out:
                key += "′"
            points = x.get("points")
            stem = spans(p["start"], p["parts"][0]["start"], body, heights) if x is not p else []
            regions = spans(start, end, body, heights)
            text = " ".join(doc[n - 1].get_text(clip=(0, a, doc[n - 1].rect.width, b)) for n, a, b in stem + regions)
            own = {n for n, *_ in stem + regions}
            refs = {pages.get(int(n)) for n in re.findall(r"\bpage\s+(\d+)\b(?!\s*(?:/|of\s+\d))", text, re.I)}
            out[key] = {"problem": name, "points": int(points) if points and float(points).is_integer() else points,
                        "bonus": bool(x.get("bonus") or p.get("bonus") or re.search("extra|bonus", p["q"], re.I)),
                        "regions": regions, "context": stem, "refs": sorted(refs - own - {None}), "why": list(p["why"])}
    return out


def picture(doc, task):
    """Only the selected question, its stem and the pages it refers to."""
    images = [render(doc[n - 1], 2, (10, top, doc[n - 1].rect.width - 10, bottom))
              for n, top, bottom in task["context"] + task["regions"]]
    return images + [render(doc[n - 1], 2) for n in task["refs"]]


def stack(images):
    width = max(x.width for x in images)
    canvas = Image.new("RGB", (width, sum(x.height + 10 for x in images)), "#d1dae3")
    y = 0
    for im in images:
        canvas.paste(im, ((width - im.width) // 2, y))
        y += im.height + 10
    return canvas
