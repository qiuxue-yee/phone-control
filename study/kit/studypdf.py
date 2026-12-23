"""Study kit PDF tool: crop problems out of course PDFs, merge or split them into books, check, compile.

    phone study kit find PDF [--pattern REGEX]          its problems, parts and points, what is doubtful about them, and
                                                        the file this list is kept in: correct a wrong list there and
                                                        draft (and grading) use yours. --pattern lists matching lines
    phone study kit draft PDF [--answers SOL.pdf] [--label "Rec 19"]
                                                        a spec draft for one PDF: one item per problem, one sub per
                                                        part, answers paired by problem number. Problems come from
                                                        study/outline.py. "why" (on a section or an item) and
                                                        "confirm" say what to check in the picture: look, correct,
                                                        then delete the line; check reports every "why" left.
    phone study kit check SPEC.json                     no cut lines, no empty or answer-leaking crops, nothing missing;
                                                        "answers_now": problems marked "missing" whose answers have
                                                        turned up in the course folder, each ready to paste
    phone study kit build SPEC.json                     crop everything, write the book (+ answer book), compile
    phone study kit tex FILE.tex                        compile any .tex with the kit styles (XeLaTeX);
                                                        note sheets also get their blank space measured

A spec is one JSON file. Merge = items from many PDFs (concatenate drafts); split = several specs over one PDF.

{
  "course": "21-241", "short": "Exam 3 review", "title": "Exam 3 Review", "subtitle": "Recitations 13-19",
  "source": "Canvas, Fall 2026",
  "toc": true,                                          (a contents table first; use it for books over ~20 pages)
  "output": "output/exam3-review.pdf",                  (paths relative to the spec's folder)
  "answers": "output/exam3-review-answers.pdf",         (optional answer book)
  "checked": "12-21",                                   (when Canvas was last checked for missing answers)
  "expected": ["Rec 13", "Rec 14"],                     (every name must start some item's label)
  "sections": [{"title": "Rec 13 · Oct 29 · Inner products", "items": [
      {"label": "Rec 13 Q2", "pdf": "materials/rec13.pdf", "must": true,
       "subs": [{"page": 1, "y": [118, 200], "space": "3.5cm"},          (stem + (a), then writing space)
                {"page": 1, "y": [200, 260], "space": "3.5cm"},          ((b))
                {"parts": [{"page": 1, "y": [690, 740]}, {"page": 2, "y": [72, 120]}], "space": "0cm"}],
       "answer": {"pdf": "materials/rec13-sol.pdf", "parts": [{"page": 1, "y": [100, 400]}]}},
      {"label": "Rec 14 Q1", "pdf": "materials/rec14.pdf", "page": 1, "y": [90, 300], "space": "0cm",
       "answer": "missing"},                                              (not released yet)
      {"label": "Practice Exam 2", "pdf": "materials/pe2.pdf", "pages": "1-6", "whole": true}   (a mock: pages as they are)
  ]}]
}
Pages count from 1; y is in PDF points from the top of the page. A sub's page break is allowed; a sub never splits.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pymupdf as fitz

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT.parent))
import outline  # noqa: E402
from paper import course_folder, in_order, named  # noqa: E402
TEX = KIT / "tex"
PAGE_ROOM = 600.0           # pt, how tall a crop may print: the text height less a problem's name line and title
TEXT_WIDTH = 468.0          # pt, the text width of studyproblems.sty (letter, 1in margins)
PAD = 6                     # pt left around the ink of a crop, left and right
FLOW = 70.0                 # pt: an answer is placed in pieces about this tall, so it runs on over the pages
GAP = 3.0                   # pt of blank an answer may be cut in: more than between a fraction's top and its bar
ANSWER_WORDS = re.compile(r"^\s*(solutions?|answers?|proof)\s*[.:]", re.I | re.M)
NOTHING = "没有认出任何题：看原卷的图，手写题目清单，再重跑"
HEADING = re.compile(r"^[A-Z][a-z]+(?:[ -][A-Za-z][a-z]*){0,3}:?$")   # "Recitation Problems", "Additional Practice"
LEADS_ON = re.compile(r":\s*$|^\W*(solution|answer|proof)\W*$", re.I)      # a line that must not end a page
OWN_SPACE = 60              # pt of blank below a part's last line: the original already leaves writing space
SHEET_GAP = 0.05            # a note-sheet column may end at most 5% above the bottom margin


# ---------------------------------------------------------------- reading PDFs
def needs_ocr(page) -> bool:
    return _cached("needs_ocr", page, lambda: outline.needs_ocr(page))


def lines(page) -> list[tuple[float, float, str]]:
    """(top, bottom, text) of every text line on the page (a scanned page: what OCR read)."""
    if needs_ocr(page):
        return sorted((l.top, l.bottom, l.text) for l in outline.ocr_lines(page))
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            text = "".join(s["text"] for s in ln["spans"]).strip()
            if text:
                out.append((ln["bbox"][1], ln["bbox"][3], text))
    return sorted(out)


def find(pdf: str, pattern: str | None = None) -> list[dict]:
    """The lines where problems and parts start (or the lines that match PATTERN)."""
    if not pattern:
        found = outline.of_pdf(pdf)
        starts = {tuple(x["start"]): None for p in found["problems"] for x in [p, *p["parts"]]}
    hits = []
    with fitz.open(pdf) as doc:
        for i, page in enumerate(doc, 1):
            for l in outline.page_lines(page):
                if re.search(pattern, l.text, re.I) if pattern else (i, round(l.top, 1)) in starts:
                    hits.append({"page": i, "y": round(l.top, 1), "text": l.text[:70]})
    return hits


def ink_bottom(page, y0: float, y1: float) -> float:
    """The lowest ink (text, drawing, picture) between y0 and y1; y0 when there is none."""
    band = fitz.Rect(0, y0, page.rect.width, y1)
    ys = [b[3] for b in page.get_text("blocks", clip=band) if b[4].strip()]
    ys += [d["rect"].y1 for d in drawings(page) if d["rect"].intersects(band) and d["rect"].width < page.rect.width * .9]
    ys += [i["bbox"][3] for i in page.get_image_info() if fitz.Rect(i["bbox"]).intersects(band)]
    ys = [y for y in ys if y <= y1 + 1]
    return max(ys, default=y0)


def drawings(page) -> list[dict]:
    """The page's drawings that show: a white box behind an embedded figure can reach far beyond it."""
    white = lambda c: c is None or min(c) > .98
    return _cached("drawings", page, lambda: [d for d in page.get_drawings() if not (white(d["color"]) and white(d["fill"]))])


def blank_rows(page, right: float | None = None) -> list[bool]:
    """One flag per half point down the page: True where the row has no ink, not even a faint edge (inside 4% side margins, or
    from the left margin to RIGHT, in points, for one text column)."""
    return _cached(f"blank{right}", page, lambda: _blank_rows(page, right))


def _blank_rows(page, right):
    ink, allowed = ink_rows(page, right)
    return [n <= allowed for n in ink]


def gray(page):
    """The page as a gray picture, two pixels per point."""

    def draw():
        pix = page.get_pixmap(dpi=144, colorspace=fitz.csGRAY)
        return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    return _cached("gray", page, draw)


def ink_rows(page, right: float | None = None) -> tuple[list[int], int]:
    """Inked pixels per half point down the page (same area as blank_rows), and how many still count as blank:
    none on a clean PDF (even a faint glyph edge is ink), a few specks of dust on a scan."""
    return _cached(f"ink{right}", page, lambda: _ink_rows(page, right))


def _ink_rows(page, right):
    img = gray(page)
    side = int(img.shape[1] * 0.04)
    end = int(right * 2) + 2 if right else img.shape[1] - side
    paper = int(np.percentile(img, 75))                  # 255 for a clean PDF, lower and noisy for a scan
    if paper >= 254:
        return (img[:, side:end] <= 250).sum(axis=1).tolist(), 0
    return (img[:, side:end] < paper - 60).sum(axis=1).tolist(), max(2, (end - side) // 400)


def segments(pdf: Path) -> list[dict]:
    """Problems in reading order, cut into pieces: {"num", "section", "why", "subs": [[(page, y0, y1), ...], ...]}.
    Which problems there are comes from outline.py; the stem rides with the first part."""
    out: list[dict] = []
    found = outline.of_pdf(pdf)["problems"]
    with fitz.open(pdf) as doc:
        body, _ = outline.read(doc)
        per = {i: [(l.top, l.low, l.text, l.left) for l in ls] for i, ls in body.items()}
        starts = []                                        # (page, y, kind, problem)
        for p in found:
            heads = [x["start"] for x in p["parts"]]
            starts.append((*p["start"], "problem+part" if p["start"] in heads else "problem", p))
            for at in heads:
                if at != p["start"] and tuple(at) != starts[-1][:2]:     # "(a) ...  (b) ..." side by side: one piece
                    starts.append((*at, "part", p))

        def clear(pg: int, y: float, floor: float) -> tuple[float | None, float]:
            """The blank pixel row nearest above a start (a little below is fine too), never above the middle of
            the line just over it. Also returns the least-inked row there, for when no row is blank: lines
            that touch, or a figure beside the text running past the start (tidy() then gives the figure
            wholly to one side)."""
            page = doc[pg - 1]
            # the line just above; a math-only row reaching down into the start's line is part of it
            # ("Let A = [matrix]": the matrix's top row sits higher than "6."), so look past it
            math = lambda r: not re.search(r"[A-Za-z]{2}", r[2])
            # a row reaching well down into the start's line is part of it ("and v2 = [matrix]" beside "3. Let")
            above = [r for r in per[pg] if r[0] < y - 2 and not (r[1] > y + 3 and (math(r) or r[0] > y - 12))]
            # math rows pressed against the start ("a a a", the top row of its matrix) go with it; one that begins
            # at the margin ends the text above
            edge = min([y] + [r[0] for r in per[pg] if r[0] < y - 2 and r not in above and math(r)])
            left = next((r[3] for r in per[pg] if abs(r[0] - y) < .5), 0)
            while above and math(above[-1]) and edge - above[-1][1] < 4 and above[-1][3] > left + 30:
                edge = above.pop()[0]
            floor = max([floor] + [l.low for l in outline.page_lines(page) if l.low < y - 2
                                   and (not per[pg] or l.low < per[pg][0][0])])     # the running head over the text
            if above:
                floor = max(floor, (above[-1][0] + above[-1][1]) / 2)
            # a little below the start is fine too: its row top can sit high because of a tall symbol (a sum
            # sign, a matrix), so look down to the middle of its own row
            own = next((r[1] for r in per[pg] if abs(r[0] - y) < .5), y + 8)
            down = max(8, min(20, int(own - y)))
            steps = [y - d / 2 for d in range(2, max(3, int((y - floor) * 2)))] + [y + d / 2 for d in range(0, down)]
            ink, _ = ink_rows(page)
            at = lambda c: min(len(ink) - 1, max(0, int(c * 2)))
            middle = lambda c: at(c) / 2 + .25             # the middle of that pixel row: rounding stays inside it
            least = middle(min(steps, key=lambda c: (ink[at(c)], abs(c - y))))
            rows = blank_rows(page)
            boxes = line_boxes(page)                       # a blank row between two text lines beats one that
            for free in (True, False):                     # only falls between the pieces of a matrix bracket
                for c in steps:
                    if rows[at(c)] and (not free or not any(b.y0 + 1 < c < b.y1 - 1 for b in boxes)):
                        return over(rows, at(c), at(above[-1][1] if above else floor), ink, page.rect.width) / 2 + .25, least
            return None, least

        cleared = []
        for pg, y, kind, value in starts:
            prev = cleared[-1][1] if cleared and cleared[-1][0] == pg else 0
            c, least = clear(pg, y, prev + 4)
            if c is None and not kind.startswith("problem"):
                continue                                   # no clean gap: this part stays with the one above
            cleared.append((pg, (c if c is not None else least) + 1, kind, value))
        # a section title just over a problem ("Recitation Problems") belongs to neither neighbour: the one
        # above stops over it
        for k, (pg, y, kind, value) in enumerate(cleared):
            stop = y
            if kind.startswith("problem") and k:
                above = [r for r in per[pg] if r[1] <= y + 1 and r[0] < y - 2]
                look = {l.top: (l.bold, l.size or 0) for l in body[pg]}      # or it is larger than the problem's own line
                bold, size = look.get(above[-1][0], (False, 0)) if above else (False, 0)
                larger = bold and size > 1.2 * next((s for t, (_, s) in look.items() if abs(t - value["start"][1]) < .5), 1e4)
                if len(above) >= 2 and (HEADING.match(above[-1][2]) or larger) and not outline.label(above[-1][2]) \
                        and y - above[-1][1] < 40 and above[-1][0] - above[-2][1] >= 8:
                    rows = blank_rows(doc[pg - 1])         # the blank row just over the title (a figure
                    head = above[-1][0]                    # may fill the space above it)
                    stop = next((c for c in (head - 1 - d / 2 for d in range(16))
                                 if rows[min(len(rows) - 1, max(0, int(c * 2)))]), head - 1)
            # one long rule between the text above and this start separates the two problems: it belongs to neither
            if kind.startswith("problem"):
                over_it = max((r[1] for r in per[pg] if r[1] <= y + 1), default=0)
                rules = [d["rect"] for d in drawings(doc[pg - 1]) if d["rect"].height < 2
                         and d["rect"].width > doc[pg - 1].rect.width * .55 and over_it < d["rect"].y0 < stop]
                if len(rules) == 1:
                    stop = rules[0].y0 - 1
            cleared[k] = (pg, y, kind, value, stop)
        starts = cleared
        for k, (page, y, kind, value, _) in enumerate(starts):
            nxt = starts[k + 1] if k + 1 < len(starts) else None
            stop = value["end"] if not nxt or nxt[2].startswith("problem") else None    # where the list says it ends
            pieces = []
            for pg in range(page, min((nxt[0], stop[0]) if nxt and stop else (nxt or stop)[:1]) + 1):
                ls = per[pg]
                if not ls:
                    continue
                top = y - 1 if pg == page else body[pg][0].high - 3
                # to the next start, else to the last text or figure on the page ("the figure below")
                below = [r[1] for r in ls] + [g.y1 for g in figures(doc[pg - 1]) if g.y0 >= top - 2
                                               and g.height > 20 and (g.y0 < doc[pg - 1].rect.height * .85     # not a footer rule or logo
                                                                      or g.width > doc[pg - 1].rect.width * .4)]
                last = max(r[1] for r in ls)               # a page number under the text is not part of it
                foot = min((l.top - 1 if l.top >= last else (l.top + l.low) / 2 - .5     # its row may touch the text's
                            for l in outline.page_lines(doc[pg - 1]) if (l.top + l.low) / 2 > last), default=max(below) + 4)
                end = nxt[4] - 1 if nxt and pg == nxt[0] else max(last, min(max(below) + 3, foot))
                if not (nxt and pg == nxt[0]) and is_scan(doc[pg - 1]):
                    end = max(end, _last_pen(doc[pg - 1], end))
                if stop and pg == stop[0] and stop[1] < (nxt[1] - 25 if nxt and pg == nxt[0] else max(r[1] for r in ls)):
                    end = stop[1]                          # a list corrected by hand may end a problem early
                # above the next problem on a new page: real text, not the arrow over its first symbol
                if end - top > 4 and (pg == page or any(top <= r[0] < end and (end - top > 20 or len(r[2]) > 2) for r in ls)):
                    pieces.append((pg, round(top, 1), round(end, 1)))
            if kind.startswith("problem") or not out:
                out.append({"num": value["q"], "section": value.get("section", ""), "why": value["why"],
                            "parts": len(value["parts"]), "subs": [pieces]})
                stem_alone = kind == "problem"             # the first part joins the stem: a stem is never alone
            elif stem_alone:
                out[-1]["subs"][0] += pieces
                stem_alone = False
            else:
                out[-1]["subs"].append(pieces)
    for p in out:                                          # glue touching pieces on the same page
        p["subs"] = [_glue(sub) for sub in p["subs"] if sub]
    return [p for p in out if p["subs"]]


def over(rows: list[bool], c: int, stop: int, ink: list[int], width: float) -> int:
    """From blank row C, step over thin strips of ink just above it that belong to what follows (the bar of a root,
    the top edge of a bracket, an arrow): thinner than 5 pt and nearer to C than to the ink above them.
    A rule across the page is not one."""
    while True:
        low = next((k for k in range(c, stop, -1) if not rows[k]), stop)            # the strip's last row
        top = next((k for k in range(low, stop, -1) if rows[k]), stop)              # blank again
        far = next((k for k in range(top, stop, -1) if not rows[k]), stop)
        if low <= stop or top <= stop or low - top > 10 or c - low >= top - far \
                or max(ink[top + 1:low + 1], default=0) > width:                    # two pixels per point: half the page
            return c
        c = top


def _glue(pieces: list[tuple]) -> list[tuple]:
    out = []
    for pg, a, b in pieces:
        if out and out[-1][0] == pg and a <= out[-1][2] + 1:
            out[-1] = (pg, out[-1][1], b)
        else:
            out.append((pg, a, b))
    return out


def own_space(pdf: Path, pieces: list[tuple]) -> bool:
    with fitz.open(pdf) as doc:
        page, y0, y1 = pieces[-1]
        return y1 - ink_bottom(doc[page - 1], y0, y1) > OWN_SPACE


def _answers(mine: list[dict], answers: Path) -> tuple[list[dict | str], list[str]]:
    """The answer crop of each of MY problems in the PDF ANSWERS ("missing" when it is not there), and what is odd."""
    theirs = segments(answers)
    order = lambda ps: {name: k for k, name in enumerate(dict.fromkeys(p["section"] for p in ps))}
    of, to = order(mine), order(theirs)                    # sections pair by name, else by their order
    same = set(of) == set(to)
    key = lambda p, names: (p["section"] if same else names[p["section"]], p["num"])
    sol = {key(p, to): p for p in theirs}
    why = [f"答案 PDF：{w}" for w in outline.of_pdf(answers)["why"]]
    follow = in_order(mine, theirs, lambda p: p["parts"])
    if follow:
        sol = {key(p, of): a for p, a in zip(mine, theirs)}
        why.append("答案每份重新从 1 编号，是按先后顺序配的：对一下第一题、中间一题和最后一题")
    extra = [num for section, num in sol if (section, num) not in {key(p, of) for p in mine}]
    if extra:
        why.append("答案里有、题目里没认出的题：" + "、".join(extra))
    out = []
    for p in mine:
        a = sol.get(key(p, of))
        if not a:
            out.append("missing"); continue
        pieces = _glue([x for s in a["subs"] for x in s])
        out.append({"pdf": str(answers), "parts": [{"page": pg, "y": [y0, y1]} for pg, y0, y1 in pieces]})
        if len({pg for pg, _, _ in pieces}) > 1:
            out[-1]["confirm"] = "runs onto the next page: make sure that page is still this answer"
    return out, why


def answers_now(spec: dict, base: Path) -> list[dict]:
    """Problems marked "missing" whose answers have turned up since."""
    waiting: dict[Path, list[dict]] = {}
    for item in (i for section in spec["sections"] for i in section["items"] if i.get("answer") == "missing"):
        if (base / item["pdf"]).exists():
            waiting.setdefault((base / item["pdf"]).resolve(), []).append(item)
    out = []
    for pdf, items in waiting.items():
        files = named(pdf, course_folder(pdf) or pdf.parent, answers=True)
        if not files:
            continue
        mine = segments(pdf)
        answers, _ = _answers(mine, max(files, key=lambda f: f.stat().st_mtime))
        for item in items:
            at = subs_of(item)[0]["parts"][0]
            y0, y1 = at.get("y") or (0, 1e4)
            shared = [sum(max(0, min(b, y1) - max(a, y0)) for sub in p["subs"] for pg, a, b in sub if pg == at["page"])
                      for p in mine]
            if max(shared, default=0) > 0 and answers[shared.index(max(shared))] != "missing":
                out.append({"label": item["label"], "answer": answers[shared.index(max(shared))]})
    return out


def draft(pdf: str, answers: str | None = None, label: str | None = None, space: str = "3.5cm") -> dict:
    """A spec draft: problems, parts and answers found automatically; check it, then fix what is wrong."""
    src = Path(pdf).resolve()
    label = label or src.stem
    mine = segments(src)
    why = list(outline.of_pdf(src)["why"])
    sol = []
    if answers:
        sol, odd = _answers(mine, Path(answers).resolve())
        why += odd
    items = []
    for k, p in enumerate(mine):
        subs = []
        for pieces in p["subs"]:
            keep = own_space(src, pieces)                  # the original's own blank space is kept, nothing added
            sub = {"parts": [{"page": pg, "y": [a, b]} for pg, a, b in pieces], "space": "0cm" if keep else space}
            if len({pg for pg, _, _ in pieces}) > 1:
                sub["confirm"] = "runs onto the next page: make sure that page is still this problem"
            subs.append(sub)
        name = f"Q{p['num']}" if p["num"][0].isdigit() else p["num"]
        item = {"label": " ".join(x for x in (label, p["section"], name) if x), "pdf": str(src), "subs": subs}
        if p["why"]:
            item["why"] = list(p["why"])
        if answers:
            item["answer"] = sol[k]
        items.append(item)
    if not items:
        why = [NOTHING]
    return {"title": label, "output": f"output/{label}.pdf",
            **({"answers": f"output/{label}-answers.pdf"} if answers else {}),
            "sections": [{"title": label, **({"why": why} if why else {}), "items": items}]}


def subs_of(item: dict) -> list[dict]:
    """Every crop of an item with its writing space. Old forms (page/y, parts, pages) are one sub."""
    if "subs" in item:
        return [{"parts": s["parts"] if "parts" in s else [{"page": s["page"], "y": s.get("y")}],
                 "space": s.get("space", "0cm")} for s in item["subs"]]
    return [{"parts": regions(item), "space": item.get("space", "4cm")}]


def regions(item: dict) -> list[dict]:
    if "parts" in item:
        return item["parts"]
    if "pages" in item:
        a, _, b = str(item["pages"]).partition("-")
        return [{"page": p} for p in range(int(a), int(b or a) + 1)]
    return [{"page": item["page"], "y": item.get("y")}]


def rect(page, part: dict):
    """The region to cut. Without "x", the side margins are trimmed to the ink (text, drawings, pictures) in it."""
    r = page.rect
    y0, y1 = part.get("y") or (0, r.height)
    if part.get("x"):
        return fitz.Rect(part["x"][0], y0, part["x"][1], y1)
    band = fitz.Rect(0, y0, r.width, y1)
    if is_scan(page):                                      # one picture: what is written on it, print or pen
        dark = _cached("scan", page, lambda: _scan_ink(page))[max(0, int(y0 * 2)):int(y1 * 2)]
        edge = int(dark.shape[1] * .015)                   # the shadow along the paper's edge
        columns = np.flatnonzero(dark[:, edge:dark.shape[1] - edge].sum(axis=0) >= 2)
        if len(columns):
            return fitz.Rect(max(0, (columns[0] + edge) / 2 - PAD), y0, min(r.width, (columns[-1] + edge + 1) / 2 + PAD), y1)
        return band
    ink = [fitz.Rect(b[:4]) for b in page.get_text("blocks", clip=band)]
    lines_drawn = _cached("drawn", page, lambda: [fitz.Rect(d["rect"]) + (-.5, -.5, .5, .5) for d in drawings(page)])
    ink += [d & band for d in lines_drawn if d.y0 < y1 and d.y1 > y0]           # padded: a line has no area
    ink += [fitz.Rect(i["bbox"]) for i in page.get_image_info() if fitz.Rect(i["bbox"]).intersects(band)]
    ink = [b for b in ink if b.width < r.width * 0.9]           # page-wide frames and rules do not count
    if not ink:
        return band
    return fitz.Rect(max(0, min(b.x0 for b in ink) - PAD), y0, min(r.width, max(b.x1 for b in ink) + PAD), y1)


_CACHE: dict = {}


def _cached(kind: str, page, make):
    """Per-page results reused across calls (a book asks about the same page many times)."""
    key = (kind, page.parent.name, page.number, page.parent.page_count)
    if key not in _CACHE:
        if len(_CACHE) > 200:
            _CACHE.clear()
        _CACHE[key] = make()
    return _CACHE[key]


def _merge(rects: list, gap: float) -> list:
    """Merge rectangles closer than GAP into groups (one pass, sorted by top edge)."""
    groups = [tuple(r) for r in rects]                 # plain numbers: a 3D plot is thousands of small pieces
    while True:
        pieces, groups = sorted(groups, key=lambda r: r[1]), []
        for r in pieces:
            hit = [g for g in groups if g[3] + gap > r[1] and g[1] - gap < r[3] and g[2] + gap > r[0] and g[0] - gap < r[2]]
            if hit:
                groups = [g for g in groups if g not in hit]
                r = (min(r[0], *(g[0] for g in hit)), min(r[1], *(g[1] for g in hit)),
                     max(r[2], *(g[2] for g in hit)), max(r[3], *(g[3] for g in hit)))
            groups.append(r)
        if len(groups) == len(pieces):                 # merging can bring groups into touch: repeat until stable
            return [fitz.Rect(g) for g in groups]


def figures(page) -> list:
    """Drawings and pictures merged into whole figures (pieces closer than 3 pt belong together).
    Lines have no area, so every piece is padded by half a point first."""
    return _cached("figures", page, lambda: _figures(page))


def _figures(page) -> list:
    r = page.rect
    rects = [fitz.Rect(d["rect"]) + (-.5, -.5, .5, .5) for d in drawings(page)
             if d["rect"].width < r.width * .9 and d["rect"].height < r.height * .9]
    rects += [fitz.Rect(i["bbox"]) for i in page.get_image_info()          # a scanned page is one picture:
              if not (i["bbox"][2] - i["bbox"][0] > r.width * .8 and i["bbox"][3] - i["bbox"][1] > r.height * .6)]
    # a picture with lines of print in it is text somebody pasted, perhaps several problems, and no figure
    rects = [f for f in rects if not needs_ocr(page) or sum(b.width > 60 and f.contains(b) for b in line_boxes(page)) < 3]
    rects = _merge(rects, 3)
    # labels and strokes set in a font ("P", "θ", an axis drawn as a glyph) belong to the figure they touch;
    # a fraction bar or an underline is no figure: it takes nothing in, or one formula swallows the next
    small = [b for b in line_boxes(page) if b.width < 40 and b.height < 25]
    for _ in range(5):
        grew = False
        for i, f in enumerate(rects):
            if f.height < 12 or f.width < 12:
                continue
            for b in small:
                if (f + (-2, -2, 2, 2)).intersects(b) and not f.contains(b):
                    rects[i] = f = fitz.Rect(f) | b; grew = True
        if not grew:
            break
    return rects


def tidy(page, clip):
    """Clean the edges of a crop when a figure sits across the cut.
    The figure goes to the problem holding most of it: that crop grows to take it in, but never into the
    next problem's text. Whatever of a foreign figure or a foreign text line still shows inside a crop is
    whited out. Returns (crop rectangle, white-out rectangles in page coordinates)."""
    y0, y1 = clip.y0, clip.y1
    boxes = line_boxes(page)
    top, bottom = y0, y1
    figs = figures(page)
    for f in figs:
        if f.y0 < y1 and f.y1 > y0 and (f.y0 < y0 or f.y1 > y1) and y0 <= (f.y0 + f.y1) / 2 <= y1:
            # stop at the neighbour's text only where it sits beside the figure; text elsewhere is whited out
            side = [b for b in boxes if b.x1 > f.x0 and b.x0 < f.x1 and not f.contains(b)]
            floor = max([b.y1 for b in side if (b.y0 + b.y1) / 2 < y0] or [0])
            ceiling = min([b.y0 for b in side if (b.y0 + b.y1) / 2 > y1] or [page.rect.height])
            top, bottom = min(top, max(f.y0 - 1, floor + .5)), max(bottom, min(f.y1 + 1, ceiling - .5))
    xs = [f.x0 - 2 for f in figs if f.y0 < bottom and f.y1 > top and y0 <= (f.y0 + f.y1) / 2 <= y1]
    grown = fitz.Rect(min([clip.x0] + xs), top, max([clip.x1] + [f.x1 + 2 for f in figs
                      if f.y0 < bottom and f.y1 > top and y0 <= (f.y0 + f.y1) / 2 <= y1]), bottom)
    grown &= page.rect
    rows = blank_rows(page)
    inked = {e: not rows[min(len(rows) - 1, max(0, int(e * 2)))] for e in (y0, y1)}
    whites = []
    for f in figs:                                                   # a foreign figure's stray piece
        if f.y0 < bottom and f.y1 > top and not (y0 <= (f.y0 + f.y1) / 2 <= y1):
            whites.append(f & grown)
    own = [f + (-2, -2, 2, 2) for f in figs if y0 <= (f.y0 + f.y1) / 2 <= y1]
    for b in boxes:                                                  # a foreign line reaching over an edge
        center = (b.y0 + b.y1) / 2
        if y0 <= center <= y1 or any(f.contains(b) for f in own):
            continue
        hit = b & grown
        if hit.height <= .5 or hit.width <= 0:
            continue
        if hit.y0 < y0 - .5 or hit.y1 > y1 + .5:                      # in the band the crop grew by
            whites.append(hit)
        elif inked[y0 if center < y0 else y1] or any(w.intersects(b) for w in whites):
            whites.append(hit)                                       # its ink really crosses the cut
    return grown, [w + (-.8, -.8, .8, .8) for w in whites if not w.is_empty]


def line_boxes(page) -> list:
    if needs_ocr(page):
        return [fitz.Rect(l.left, l.top, l.right, l.bottom) for l in outline.ocr_lines(page)]
    return _cached("lines", page, lambda: [
        fitz.Rect(ln["bbox"]) for b in page.get_text("dict")["blocks"] for ln in b.get("lines", [])
        if "".join(sp["text"] for sp in ln["spans"]).strip()])


# ---------------------------------------------------------------- checking
def check_crop(pdf: Path, part: dict, answer: bool) -> list[str]:
    problems = []
    with fitz.open(pdf) as doc:
        if part["page"] < 1 or part["page"] > doc.page_count:
            return [f"page {part['page']} does not exist (the file has {doc.page_count})"]
        page = doc[part["page"] - 1]
        cut_at = rect(page, part)
        clip, whites = tidy(page, cut_at)
        figs = [f for f in figures(page) if f.y0 < cut_at.y1 and f.y1 > cut_at.y0]
        text = page.get_text(clip=clip).strip()
        has_layer = bool(page.get_text().strip())
        if has_layer and not text:
            problems.append(f"page {part['page']}: the crop has no text")
        left = gray(page).copy()
        for w in whites:
            left[max(0, int(w.y0 * 2)):int(w.y1 * 2) + 1, max(0, int(w.x0 * 2)):int(w.x1 * 2) + 1] = 255
        left = left[int(clip.y0 * 2):int(clip.y1 * 2) + 1, int(clip.x0 * 2):int(clip.x1 * 2) + 1]
        if left.size and left.min() > 200:
            problems.append(f"page {part['page']}: nothing is left on the crop, it is white")
        rows = blank_rows(page)
        inked = [e for e in (cut_at.y0, cut_at.y1) if not rows[min(len(rows) - 1, max(0, int(e * 2)))]]
        for top, bottom, line in lines(page):
            # a line is cut when the edge has ink and more than 2 pt of the line lies on each side of it;
            # a label inside a figure goes wherever its figure goes, so it does not count
            if not any(top + 2 < edge < bottom - 2 for edge in inked) or (
                    not page.rect.height * .13 < top < page.rect.height * .85 and outline.PAGE_MARK.search(line)):      # tidy() whites it out
                continue
            mine = [b for b in line_boxes(page) if abs(b.y0 - top) < .5 and abs(b.y1 - bottom) < .5]
            if mine and not is_scan(page) and all(           # the ink in that row is a figure beside this line
                    gray(page)[int(e * 2), int(max(0, b.x0) * 2):int(b.x1 * 2) + 1].min(initial=255) > 250
                    for b in mine for e in inked if top + 2 < e < bottom - 2):
                continue
            in_figure = any((f + (-2, -2, 2, 2)).contains(b) for f in figs for b in mine)
            if not in_figure:
                problems.append(f"page {part['page']}: cuts through the line \"{line[:40]}\" (y {top:.0f}-{bottom:.0f})")
        leak = None if answer else ANSWER_WORDS.search(text)
        if leak:
            problems.append(f"page {part['page']}: a line starts with \"{leak.group(0).strip()}\" (answer leaking?)")
    return problems


def check(spec_path: str) -> dict:
    spec, base = load(spec_path)
    report, labels, missing_answers = [], [], []
    for section in spec["sections"]:
        report += [f"{section.get('title', '')}: 可疑：{w}" for w in section.get("why", [])]
        for item in section["items"]:
            labels.append(item["label"])
            report += [f"{item['label']}: 可疑：{w}" for w in item.get("why", [])]
            pdf = base / item["pdf"]
            if not pdf.exists():
                report.append(f"{item['label']}: missing file {item['pdf']}"); continue
            if not item.get("whole"):
                for sub in subs_of(item):
                    for part in sub["parts"]:
                        report += [f"{item['label']}: {p}" for p in check_crop(pdf, part, False)]
            a = item.get("answer")
            if a == "missing":
                missing_answers.append(item["label"])
            elif a:
                if not (base / a["pdf"]).exists():
                    report.append(f"{item['label']}: missing answer file {a['pdf']}")
                else:
                    for part in regions(a):
                        report += [f"{item['label']} answer: {p}" for p in check_crop(base / a["pdf"], part, True)]
            elif spec.get("answers") and not item.get("whole"):
                report.append(f"{item['label']}: no answer (write \"missing\" if it is not released yet)")
    if not labels:
        report.append(NOTHING)
    dup = sorted({x for x in labels if labels.count(x) > 1})
    report += [f"{x}: appears twice" for x in dup]
    missing = [e for e in spec.get("expected", []) if not any(l.startswith(e) for l in labels)]
    report += [f"expected but not in the book: {e}" for e in missing]
    return {"ok": not report, "items": len(labels), "problems": report, "answers_not_released": missing_answers,
            "answers_now": answers_now(spec, base)}


# ---------------------------------------------------------------- building
def load(spec_path: str) -> tuple[dict, Path]:
    p = Path(spec_path).resolve()
    return json.loads(p.read_text(encoding="utf-8")), p.parent


def crop_to_pdf(src: Path, parts: list[dict], dest: Path) -> tuple[float, float]:
    """Stack the parts (one piece may run over a page break) into one tight page; returns the left and right edge
    it has in the original."""
    with fitz.open(src) as doc:
        clips = [(doc[p["page"] - 1], *tidy(doc[p["page"] - 1], rect(doc[p["page"] - 1], p))) for p in parts]
        x0 = min(c.x0 for _, c, _ in clips)                # pieces keep their horizontal position
        width = max(c.x1 for _, c, _ in clips) - x0
        out = fitz.open()
        page = out.new_page(width=width, height=sum(c.height for _, c, _ in clips))
        y = 0.0
        for src_page, clip, whites in clips:
            target = fitz.Rect(clip.x0 - x0, y, clip.x1 - x0, y + clip.height)
            if is_scan(src_page):                          # a scan: gray paper washed to white, ink kept dark
                page.insert_image(target, stream=clean_scan(src_page, clip))
            else:
                page.show_pdf_page(target, doc, src_page.number, clip=clip)
            for w in whites:                               # a neighbour's stray piece
                page.draw_rect(fitz.Rect(w.x0 - x0, w.y0 - clip.y0 + y, w.x1 - x0, w.y1 - clip.y0 + y),
                               color=None, fill=(1, 1, 1), overlay=True)
            y += clip.height
        out.save(dest, garbage=3, deflate=True)            # a page's fonts once, not with every crop
        return x0, x0 + width


def is_scan(page) -> bool:
    """The page is one big picture (a scan or a photo)."""
    r = page.rect
    return any(i["bbox"][2] - i["bbox"][0] > r.width * .8 and i["bbox"][3] - i["bbox"][1] > r.height * .6
               for i in page.get_image_info())


def _scan_tones(page) -> tuple[float, float]:
    """(ink, paper) of a scanned page: one pair for the page, so its pieces come out equally dark."""
    img = _pixels(page, 72)
    paper = np.percentile(img, 80)
    return min(np.percentile(img, .2), paper - 60), paper  # a page with hardly any ink on it is still a white one


def _pixels(page, dpi: int, clip=None):
    """Each pixel's darkest color channel: blue or red ink counts as dark as black."""
    pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=fitz.csRGB)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).min(axis=2).astype(float)


def _scan_ink(page):
    ink, paper = _cached("tones", page, lambda: _scan_tones(page))
    return _pixels(page, 144) < (ink + paper) / 2


def _last_pen(page, y: float) -> float:
    """Where the writing that goes on just under Y ends on a scanned page: OCR misses the last line of a hand. The page
    number (near the middle), a footer far below and specks do not count."""
    dark = _cached("scan", page, lambda: _scan_ink(page))[int(y * 2):].copy()
    width = dark.shape[1]
    dark[:, :int(width * .03)] = dark[:, int(width * .97):] = dark[:, width // 2 - 80:width // 2 + 80] = False
    rows, end = np.flatnonzero(dark.sum(axis=1) >= 2), 0
    for r in rows:
        if r - end > 60:                                   # 30 points of nothing
            break
        end = r
    return min(page.rect.height, y + end / 2 + 2) if dark[:end + 1].sum() > 60 else y


def clean_scan(page, clip) -> bytes:
    """PNG of the clip at 250 dpi in gray: the paper's own shade becomes white, the ink is stretched to black."""
    import io
    from PIL import Image
    ink, paper = _cached("tones", page, lambda: _scan_tones(page))
    ink += (paper - ink) * .25                             # a pen paler than the print is black too
    top = max(ink + 30, paper - 25)
    out = np.clip((_pixels(page, 250, clip) - ink) / (top - ink) * 255, 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(out).save(buf, "PNG")
    return buf.getvalue()


def tex_escape(s: str) -> str:
    return re.sub(r"([&%$#_{}])", r"\\\1", s).replace("~", r"\textasciitilde{}")


def split_tall(src: Path, parts: list[dict], limit: float) -> list[list[dict]]:
    """Cut a crop that is taller than one page into page-size pieces: at the original's own page break first,
    else in the widest blank strip of the last third, else (inside a box) between two lines."""
    with fitz.open(src) as doc:
        out, room = [[]], limit
        for part in parts:
            page = doc[part["page"] - 1]
            y0, y1 = part.get("y") or (0, page.rect.height)
            if out[-1] and y1 - y0 > room:
                out.append([])
                room = limit
            while y1 - y0 > limit:
                ink, _ = ink_rows(page)
                spans = [(b.y0, b.y1) for b in line_boxes(page)]
                lo, hi = int((y0 + limit * .6) * 2), int((y0 + limit) * 2)
                free = lambda r: not any(a + 1 < r / 2 < b - 1 for a, b in spans)
                cut = min(range(lo, min(hi, len(ink))), key=lambda r: (not free(r), ink[r], -r)) / 2 + .25
                out[-1].append({**part, "y": [y0, cut]})
                out.append([])
                y0, room = cut, limit
            out[-1].append({**part, "y": [y0, y1]})
            room -= y1 - y0
        return out


def snug(src: Path, parts: list[dict]) -> list[dict]:
    """The same parts without the blank above the first line, so every problem stands equally far under its name, and
    a little short of what follows: ink right at the cut shows as a faint edge when the page is seen small."""
    parts = [dict(p) for p in parts]
    with fitz.open(src) as doc:
        for part, low in ((parts[0], False), (parts[-1], True)):
            page = doc[part["page"] - 1]
            y0, y1 = part.get("y") or (0, page.rect.height)
            rows = blank_rows(page)
            inked = [r for r in range(int(y0 * 2), min(len(rows), int(y1 * 2))) if not rows[r]]
            if inked:
                part["y"] = [y0, min(y1, max(inked[-1] / 2 + 1, y1 - 2.5))] if low else [max(y0, inked[0] / 2 - 1), y1]
    return parts


def flow(src: Path, parts: list[dict]) -> list[list[dict]]:
    """An answer in pieces the page may break between, cut in the widest blank strip about every FLOW points: never
    through a line, a figure or a formula. The pieces keep one common left and right edge."""
    out = []
    with fitz.open(src) as doc:
        for part in parts:
            page = doc[part["page"] - 1]
            y0, y1 = part.get("y") or (0, page.rect.height)
            y1 = min(y1, page.rect.height)
            box = rect(page, part)
            rows, text, held = blank_rows(page), lines(page), [*line_boxes(page), *figures(page)]
            strips, r = [], int(y0 * 2)                    # (middle, height) of every blank strip
            while r < min(len(rows), int(y1 * 2)):
                end = r
                while end < min(len(rows), int(y1 * 2)) and rows[end]:
                    end += 1
                over_it = max((l for l in text if l[1] <= end / 2 + 1), key=lambda l: l[1], default=(0, 0, ""))[2]
                if end - r >= GAP * 2 and not LEADS_ON.search(over_it) and not any(b.y0 + 1 < (r + end) / 4 < b.y1 - 1 for b in held):
                    strips.append(((r + end) / 4, end - r))
                r = end + 1
            while y1 - y0 > FLOW:
                near = [s for s in strips if y0 + FLOW * .5 < s[0] <= y0 + FLOW]
                cut = max(near, key=lambda s: (s[1], s[0]))[0] if near else \
                    next((m for m, _ in strips if m > y0 + FLOW), y1)
                if y1 - cut < 12:
                    break
                out.append([{**part, "y": [y0, cut], "x": [box.x0, box.x1]}])
                y0 = cut
            out.append([{**part, "y": [y0, y1], "x": [box.x0, box.x1]}])
    return out


def _shifts(lefts: list[tuple[Path, int, float]]) -> list[float]:
    """How far right each crop goes, given (source, item, left edge): as in the original, so (a) and (b) line up;
    a problem that starts well inside its page moves to the margin as a whole."""
    page, item = {}, {}
    for src, i, x in lefts:
        page[src], item[i] = min(page.get(src, x), x), min(item.get(i, x), x)
    return [x - (page[src] if item[i] - page[src] < 25 else item[i]) for src, i, x in lefts]


def write_book(spec: dict, base: Path, answers: bool) -> tuple[Path, Path]:
    """Crop everything and write the tex of the book (or of its answer book): (tex, where the PDF goes)."""
    out = base / (spec["answers"] if answers else spec["output"])
    work = out.parent / (out.stem + "_build")
    work.mkdir(parents=True, exist_ok=True)
    body, toc, n, starred = [], [], 0, 0       # body: lines of tex, and crops (see place)
    checked = spec.get("checked") or datetime.date.today().strftime("%m-%d")
    crops: list[dict] = []

    def place(command, src, item, parts, space):           # crop now; its scale and shift wait for the whole book
        img = work / f"crop{len(crops) + 1:04d}.pdf"
        x0, x1 = crop_to_pdf(src, parts, img)
        crops.append({"command": command, "img": img.name, "space": space, "left": (src, item, x0), "width": x1 - x0})
        body.append(crops[-1])
    for s_i, section in enumerate(spec["sections"]):
        # the title (and the page label for the contents) goes into the first problem's box
        pending = tex_escape(section.get("title") or f"Part {s_i + 1}") + rf"\label{{sec{s_i}}}"
        count = stars = 0
        for item in section["items"]:
            n += 1
            label = tex_escape(item["label"])
            if item.get("whole"):                          # a mock exam: its pages exactly as they are
                if not answers:
                    pages = str(item.get("pages", "-"))
                    title = pending.split("\\label")[0]
                    body.append(rf"\WholeItem{{{title or label}}}{{{(base / item['pdf']).as_posix()}}}{{{pages}}}"
                                + (rf"{{sec{s_i}}}" if pending else "{}"))
                    pending = ""
                    count += 1
                continue
            count += 1
            stars += bool(item.get("must"))
            if answers:
                a = item.get("answer")
                if a == "missing":
                    if pending:
                        body.append(rf"\PartTitle{{{pending}}}"); pending = ""
                    body.append(rf"\MissingAnswer{{{label}}}{{{checked}}}")
                    continue
                if not a:
                    continue
                src = base / a["pdf"]
                pieces = [(parts, "0pt") for parts in flow(src, snug(src, regions(a)))]
                pieces[-1] = (pieces[-1][0], "16pt")
            else:
                src, pieces = base / item["pdf"], []
                for sub in subs_of(item):
                    tall = split_tall(src, snug(src, sub["parts"]), PAGE_ROOM / 1.12)       # 1.12: the largest scale below
                    pieces += [(parts, "0pt") for parts in tall[:-1]] + [(tall[-1], sub["space"])]
            must = int(bool(item.get("must")) and not answers)
            for j, (parts, space) in enumerate(pieces):
                first = rf"\CropItem[{pending}]{{{label}}}{{@IMG@}}{{@SPACE@}}{{{must}}}{{@SCALE@}}{{@SHIFT@}}"
                place(r"\CropSub{@IMG@}{@SPACE@}{@SCALE@}{@SHIFT@}" if j else first, src, n, parts, space)
                pending = ""
        starred += stars
        toc.append(rf"{tex_escape(section.get('title', ''))} & {count} & {stars or ''} & \pageref{{sec{s_i}}} & $\square$ \\")
    # one scale for the whole book, so every problem keeps the same type size
    shifts = _shifts([c["left"] for c in crops])
    scale = min(1.12, TEXT_WIDTH / max((x + c["width"] - 2 * PAD for x, c in zip(shifts, crops)), default=TEXT_WIDTH))
    for x, c in zip(shifts, crops):                        # the ink itself, not its padding, stands at the margin
        for key, value in (("IMG", c["img"]), ("SPACE", c["space"]), ("SCALE", f"{scale:.3f}"),
                           ("SHIFT", f"{(x - PAD) * scale:.1f}")):
            c["command"] = c["command"].replace(f"@{key}@", value)
    body = [b if isinstance(b, str) else b["command"] for b in body]
    title = spec.get("title", "") + (": Answers" if answers else "")
    count = f"{n} problem{'s' * (n != 1)}" + (f", {starred} starred" if starred and not answers else "")
    source = " · ".join(x for x in (spec.get("source", ""), count) if x)
    head = [rf"\documentclass[11pt]{{article}}",
            r"\usepackage{studyproblems}",
            rf"\StudySetup{{{tex_escape(spec.get('course', ''))}}}{{{tex_escape(spec.get('short', ''))}}}",
            *([r"\AnswerBook"] if answers else []),
            r"\begin{document}",
            rf"\DocTitle{{{tex_escape(title)}}}{{{tex_escape(spec.get('subtitle', ''))}}}{{{tex_escape(source)}}}"]
    if spec.get("toc") and not answers:
        head += [r"\begin{Contents}", *toc, r"\end{Contents}", r"\newpage"]
    tex = work / (out.stem + ".tex")
    tex.write_text("\n".join(head + body + [r"\end{document}", ""]), encoding="utf-8")
    return tex, out


def build(spec_path: str) -> dict:
    spec, base = load(spec_path)
    c = check(spec_path)
    if any("missing file" in p or "missing answer file" in p or "does not exist" in p for p in c["problems"]):
        return {"ok": False, "problems": c["problems"]}
    books = [write_book(spec, base, answers) for answers in ([False, True] if spec.get("answers") else [False])]
    with ThreadPoolExecutor() as pool:                     # LaTeX is the slow part: both books at once
        for (tex, out), result in zip(books, pool.map(compile_tex, [tex for tex, _ in books])):
            if not result["ok"]:
                raise SystemExit(f"LaTeX failed: {result['errors']}")
            with fitz.open(tex.with_suffix(".pdf")) as doc:       # crops of one page each carry that page: keep it once
                doc.save(tex.with_suffix(".small.pdf"), garbage=4, deflate=True)
            tex.with_suffix(".pdf").unlink()
            tex.with_suffix(".small.pdf").replace(out)
    return {"ok": True, "made": [str(out) for _, out in books], "warnings": c["problems"], "answers_not_released": c["answers_not_released"],
            "answers_now": c["answers_now"]}


# ---------------------------------------------------------------- compiling
def sheet_gaps(pdf: Path, columns: int = 3, margin: float = 21.6) -> list[list[float]]:
    """Blank share at the bottom of each column of each page (0 = filled to the bottom margin)."""
    gaps = []
    with fitz.open(pdf) as doc:
        for page in doc:
            r = page.rect
            usable = r.height - 2 * margin
            width = (r.width - 2 * margin) / columns
            ink = [fitz.Rect(b[:4]) for b in page.get_text("blocks") if b[4].strip()]
            ink += [d["rect"] for d in drawings(page) if d["rect"].height < r.height * .8]
            row = []
            for c in range(columns):
                x0, x1 = margin + c * width, margin + (c + 1) * width
                bottom = max((b.y1 for b in ink if x0 <= (b.x0 + b.x1) / 2 < x1), default=margin)
                row.append(round(max(0.0, (r.height - margin - bottom) / usable), 3))
            gaps.append(row)
    return gaps


def compile_tex(tex: Path) -> dict:
    tex = Path(tex).resolve()
    env = dict(os.environ, TEXINPUTS=f"{TEX}{os.pathsep}{os.pathsep}")
    aux = lambda: tex.with_suffix(".aux").read_bytes() if tex.with_suffix(".aux").exists() else b""
    for _ in range(12):                                    # until the page numbers and "continued" have settled
        before = aux()
        run = subprocess.run(["xelatex", "-interaction=nonstopmode", "-halt-on-error", tex.name],
                             cwd=tex.parent, env=env, capture_output=True, text=True, encoding="utf-8",
                             errors="replace")
        if run.returncode or aux() == before:
            break
    log = tex.with_suffix(".log").read_text(encoding="utf-8", errors="replace") if tex.with_suffix(".log").exists() else ""
    errors = [l for l in log.splitlines() if l.startswith("!")][:5]
    pdf = tex.with_suffix(".pdf")
    with fitz.open(pdf) if pdf.exists() else fitz.open() as d:
        pages = d.page_count
    result = {"ok": run.returncode == 0 and not errors, "pdf": str(pdf), "pages": pages,
              "overfull": log.count("Overfull \\hbox"), "errors": errors}
    if result["ok"] and "{studysheet}" in tex.read_text(encoding="utf-8", errors="replace"):
        gaps = sheet_gaps(pdf)
        result["column_gaps"] = gaps
        if any(g > SHEET_GAP for row in gaps for g in row):
            result["ok"] = False
            result["errors"].append(f"note sheet not filled: some column ends more than {SHEET_GAP:.0%} above "
                                    "the bottom; add content or figures (not a bigger font) and rebuild")
    return result


def cli(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__); return 0
    cmd, rest = argv[0], argv[1:]

    def opt(name):
        return rest[rest.index(name) + 1] if name in rest else None
    if cmd == "find":
        if not opt("--pattern"):
            found = outline.of_pdf(rest[0])
            for p in found["problems"]:
                parts = " ".join(x["q"] for x in p["parts"])
                pts = f"  {p['points']:g} 分" if p["points"] is not None else ""
                print(f"{p.get('section', '')} {p['q']}".strip() + f"  p{p['start'][0]} y{p['start'][1]:g}{pts}"
                      + (f"  小问 {parts}" if parts else "") + "".join(f"\n    可疑：{w}" for w in p["why"]))
            for w in found["why"]:
                print("可疑：" + w)
            print(f"题目清单（错了就改这个文件）：{outline.kept_at(rest[0])}")
            return 0
        for h in find(rest[0], opt("--pattern")):
            print(f"p{h['page']:>3}  y{h['y']:>6}  {h['text']}")
        return 0
    if cmd == "draft":
        print(json.dumps(draft(rest[0], opt("--answers"), opt("--label")), ensure_ascii=False, indent=1))
        return 0
    if cmd in ("check", "build", "tex"):
        r = {"check": check, "build": build, "tex": lambda p: compile_tex(Path(p))}[cmd](rest[0])
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r["ok"] else 1
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
