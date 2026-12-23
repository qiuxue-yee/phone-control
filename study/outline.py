"""Which problems and parts a paper has, for any course. Two layers; every feature uses these and none has its
own label rules:

    label(text)      one line: does it start with a label ("Problem 3", "3.", "(b)", "10pts Task 1.2", "IV.")?
    outline(lines)   a whole document: which run of labels is the problem level, which are the parts, how many
                     points, and the reasons to doubt the answer (an empty list means: sure).

A label is not judged by a list of course formats. Every label-like line start is collected; labels that look
alike and count up from 1 form a run; the run that governs most of the document is the problem level, and a run
that starts again inside the problems is the part level.

The result is one plain dict, saved as JSON so it can be corrected by hand and read back by every feature:
    {"problems": [{"q": "2", "points": 8, "start": [page, y], "end": [page, y],
                   "parts": [{"q": "a", "start": [page, y]}], "why": []}],
     "total": 100, "why": []}
Pages count from 1; y is in PDF points from the top. The stem runs from "start" to the first part.
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

NONE_FOUND = "没有认出任何题"
ROMAN = {r: i for i, r in enumerate("i ii iii iv v vi vii viii ix x xi xii".split(), 1)}
WORDS = {"problem": "problem", "prob": "problem", "question": "question", "q": "question", "exercise": "exercise",
         "ex": "exercise", "task": "task", "checkpoint": "checkpoint", "activity": "activity", "part": "part"}
POINTS = re.compile(r"(\d+(?:\.\d+)?)\s*[-–]?\s*(?:pts?\b|points?\b|marks?\b)|[(\[]\s*(\d+)\s*%\s*[)\]]", re.I)
LABEL = re.compile(
    r"^[\s*★☆⋆]*"
    r"(?P<pts>[\[(]?\s*\d+(?:\.\d+)?\s*(?:(?:pts?|points?|marks?)\b\.?|\(?bonus\)?)\s*[\])]?[\s:.]*)?"
    r"(?:(?P<word>problem|prob|question|exercise|checkpoint|activity|task|part|ex|q)(?:\b|(?=\d))\.?\s*[#№]?\s*)?"
    r"(?P<open>[(\[]?)\s?"
    r"(?P<id>\d{1,2}[A-Z]?-\d{1,2}(?!\d)|[IVX]{1,4}\.\d{1,2}(?!\d)|\d{1,2}[A-Ha-h](?=\))|[A-Z]\d{1,2}(?=[.:]\s)|\d{1,2}\.\d{1,2}(?!\d)|\d{1,3}(?!\d)|[ivx]{1,4}(?![A-Za-z])|[IVX]{1,4}(?![A-Za-z])|[A-Za-z](?![A-Za-z]))"
    r"(?:\s(?=[)\]]))?(?P<close>[.):\]]{0,3})", re.I)
INVISIBLE = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
CONTINUED = re.compile(r"^\W*(?:continued|cont[’'.]?d?\b)", re.I)
UNNUMBERED = re.compile(r"^\W{0,2}(?:[XE]C\W{1,3})?(warm[- ]?up|bonus|extra credit|challenge)(?:\s+(?:problem|question|exercise)s?)?"
                        r"\s*(?=[.:(\[]|$)", re.I)
NUMBERS_ONLY = re.compile(r"[\d\s./|_\\,:;+=()%-]+")


@dataclass
class Label:
    kind: str                       # "n" 3 · "n.n" 2.4, 3A-1, B2 · "a" lower-case · "A" upper-case (roman numerals included)
    id: str                         # as printed: "3", "2.4", "b", "iv"
    word: str = ""                  # "problem", "task", "part"... or ""
    open: str = ""
    close: str = ""
    points: float | None = None
    bonus: bool = False
    rest: str = ""                  # the text after the label
    inner: "Label | None" = None    # "3. (a) Find": the (a)

    @property
    def look(self) -> tuple:        # what must agree for two labels to belong together
        if self.kind in "aA":                              # one paper mixes "(a)" and "a)", "(a)." and "(a)"
            return (self.kind, self.word, "", ")" if ")" in self.close else self.close[:1])
        if self.kind == "n.n":                             # "2.4", "3A-1" and "B2" are three styles
            return (self.kind, self.word, re.sub(r"\d+", "1", re.sub(r"[A-Z]+", "A", self.id)), "")
        if self.word:                                      # "Problem 1." and "Problem 3:" in one paper
            return (self.kind, self.word, self.open, "")
        return (self.kind, self.word, self.open, self.close[:1])


@dataclass
class Line:
    page: int
    top: float
    bottom: float
    left: float
    right: float
    text: str
    bold: bool | None = None        # None: unknown (OCR)
    size: float | None = None
    mono: bool = False
    pieces: list = field(default_factory=list)     # (left, text) of pieces standing apart on this row
    high: float | None = None       # top and bottom of everything on the line, tall formulas included
    low: float | None = None

    def __post_init__(self):
        self.high = self.top if self.high is None else self.high
        self.low = self.bottom if self.low is None else self.low


# ---------------------------------------------------------------- one line
TITLED = re.compile(r"^((?:[A-Z][\w’'-]*\s+){1,3})(\d{1,2})\s*([.:])(?=\s|$)")
NOT_PROBLEMS = re.compile(r"\b(theorem|definition|example|lemma|corollary|proposition|remark|claim|fact|figure|fig|table|"
                          r"page|paper|step|case|chapter|section|part|week|day|lecture|unit|recitation|homework|exam|quiz|"
                          r"version|spring|summer|fall|winter|january|february|march|april|may|june|july|august|"
                          r"september|october|november|december)\s*$", re.I)


def titled(text: str) -> Label | None:
    """"Old Exam 3. Orthogonal complements": a phrase of the author's own in front of the number."""
    m = TITLED.match(text)
    if not m or (NOT_PROBLEMS.search(m[1]) and len(m[1].split()) < 2):
        return None
    rest = text[m.end():].strip()
    return Label("n", m[2], m[1].strip().lower(), "", m[3], points(rest[:120]), rest=rest)


CODED = re.compile(r"^(?:[A-Z][\w ]{2,30}/\s*)?(?P<id>[A-Z]{2,4}\s?\d{1,2}|(?:[A-Z][a-z]+\s+){1,2}\d{1,2})\s*:(?=\s|$)")


def coded(text: str) -> Label | None:
    """"CT1:", "Free Response / FR2: isPrime [15 pts]", "Free Response 1: ...": a heading with a code of the course's own."""
    m = CODED.match(text)
    if not m or NOT_PROBLEMS.search(re.sub(r"\d+$", "", m["id"])) or label(text):
        return None
    return Label("c", re.sub(r"\s+", " ", m["id"]), points=points(text[m.end():][:120]), rest=text[m.end():].strip())


def points(text: str) -> float | None:
    m = POINTS.search(text) or re.match(r"\W{0,2}[(\[]\s*(\d{1,2})()\s*[)\]:\s]", text)    # "Problem 1. (15) Find"
    return float(m[1] or m[2]) if m else None


def label(text: str, nested: bool = False) -> Label | None:
    """The label this line starts with, or None. What it means (problem or part) needs the whole document."""
    text = INVISIBLE.sub("", text).replace("\xa0", " ")
    text = re.sub(r"^(\W*\([A-Za-z]),\s*(\d+\s*(?:pts?|points?)\.?)\)", r"\1) (\2)", text)      # "(a, 6 pts) Find"
    text = re.sub(r"^\[\s*(\d{1,2})\s*\]\s+(?=(?:\d{1,2}\.|\([a-z]\))\s)", r"[\1 pts] ", text)      # "[8]  1. (a) Find"
    m = LABEL.match(text)
    if not m:
        return None
    word = WORDS[m["word"].lower()] if m["word"] else ""
    id_, close, rest = m["id"], m["close"], text[m.end():]
    if re.fullmatch(r"\d+-\d+|[IVX]+\.\d+", id_, re.I) and (not word or not id_.isupper() and "-" not in id_):
        return None                                        # "Problem 1-1", "Problem II.3"; but "3-4 days", "v.1"
    if re.fullmatch(r"\d+[A-Ha-h]", id_):                  # "(1A)": part A of problem 1; "2a)" is read below
        letter = id_[-1]
        if m["open"]:
            return Label("A" if letter.isupper() else "a", letter, word, "(", ")", points(rest[:120]), rest=rest.strip())
        rest = letter + close + rest
        id_, close = id_[:-1], ""
    if close and not close.startswith(")") and re.match(r"[a-z\d]", rest) and not (close == "." and id_.isdigit()
                                                                             and rest[:1].isalpha()):
        return None                                        # "e.g.", "3.141", "i.e."; but "3.Find" (OCR) is one
    if not close and rest and not rest[0].isspace():
        sub = re.match(r"\(?([a-h]|i{1,3})[).]+(?=\s|$|[A-Z])", rest) if id_.isdigit() else None    # "5(a).", "1a)"
        if not sub or word == "part":
            return None if not (word and rest[0] in ",-–—/") else None
        return Label("n", id_, word, m["open"], "", _pts(m, "") if m["pts"] else None, rest=rest[sub.end():].strip(),
                     inner=Label("a", sub[1], "", "(", ")", points(rest[:60]), rest=rest[sub.end():].strip()))
    if m["open"] and not close:                            # "(a" is OCR for "(a)", but "(3 points)" is no label
        if not rest or id_.isdigit() or not rest[0].isspace():
            return None
    rest = rest.strip()
    if re.search(r"\d", id_):
        kind = "n" if id_.isdigit() else "n.n"
        if re.search(r"[a-z]", id_):
            return None                                    # "a1.", "2x-3"
        if CONTINUED.match(rest):
            return Label(kind, id_, word, m["open"], close, _pts(m, ""), rest=rest)
        if rest and NUMBERS_ONLY.fullmatch(rest) and not (close and re.search(r"[=+]", rest)) \
                and not re.match(r"[(\[]\s*\d+\s*[)\]:\s]|[-–—]\s*\d+\s*%", rest):    # "Problem 2 (15)", "Problem 2 (5: 2,3)"
            return None                                    # a row of a table: "Problem 1   20", "3  17  2"
        if re.match(r"(?:\d+\s+){2,}", rest):
            return None                                    # the head of a score table: "Problem 1 2 3 4 Total"
        if word and not close and not m["pts"] and re.match(r"[a-z]{2,}", rest):
            return None                                    # "Problem 6 covers the spectral theorem"
        if not word and not close:
            if kind == "n" and not re.match(r"[A-Z(\[⋆★*\u4e00-\u9fff]", rest):
                return None                                # a sentence or a formula that starts with a number
            if kind == "n.n" and id_[0].isdigit() and not m["pts"] and re.match(r"[\W\d]", rest) and not re.match(r"[(\[\"“]", rest):
                return None
    else:
        kind = "A" if id_.isupper() else "a"
        if not (close or (word in ("part", "problem", "question", "task", "exercise") and id_.isupper()) or
                (word == "part")):
            return None                                    # "A graph is", "I think"
        if not word and close.startswith(":"):
            return None                                    # "x: ..." names a variable
    inner = None if nested else label(re.sub(r"^\W*\d+(?:\.\d+)?\s*(?:(?:pts?|points?|marks?)\b|%)\W*?(?=\(?\w)|^[\s.:]+",
                                             "", rest, flags=re.I), True)
    if inner and (inner.word or inner.kind in ("n.n",) or not inner.close or inner.kind == kind):
        inner = None
    before = rest[:rest.find(inner.rest)] if inner and inner.rest else rest      # "9. (a) (15 points)": those of (a)
    if inner and not m["pts"]:
        own = re.split(r"(?<![\w(])\(?" + inner.id + r"\s?[.)]", before)[0]
        return Label(kind, id_, word, m["open"], close, points(own), False, rest, inner)
    return Label(kind, id_, word, m["open"], close, _pts(m, rest), bool(re.search("bonus", m["pts"] or "", re.I)),
                 rest, inner)


def _pts(m, rest):
    return float(re.search(r"\d+(?:\.\d+)?", m["pts"])[0]) if m["pts"] else points(rest[:120])


def number(lab: Label) -> tuple[tuple, int]:
    """"2.4", "3A-1", "B2": what stands before the last number, and that number."""
    m = re.fullmatch(r"(\d*)([A-Za-z ]*?)[ .-]?(\d+)", lab.id)
    return (int(m[1] or 0), m[2]), int(m[3])


def values(lab: Label) -> dict[str, int]:
    """The places this label can have in a run, by way of counting: "c" is letter 3, "i" is roman 1 or letter 9."""
    if lab.kind == "n":
        return {"n": int(lab.id)}
    if lab.kind == "n.n":
        return {"n": number(lab)[1]}
    low = lab.id.lower()
    return {**({"letter": ord(low) - 96} if len(low) == 1 else {}), **({"roman": ROMAN[low]} if low in ROMAN else {})}


OWN_NAME = re.compile(r"(?:(?P<source>\S.{0,60}?\w)\s+)?Q(?P<q>\d{1,3}[^\s:.]{0,6})$")     # "HW 03 Q1", see _own_names


# ---------------------------------------------------------------- a PDF as lines
COMMON = {"the", "of", "and", "to", "is", "that", "for", "find", "let", "show", "prove", "if", "be", "in", "with"}


def needs_ocr(page) -> bool:
    """No text layer (a scan), or one that is garbage (old PDFs whose fonts map to nonsense like "KMLON3P")."""
    text = page.get_text()
    if not text.strip():
        return bool(page.get_image_info()) or bool(page.get_drawings())
    words = re.findall(r"[A-Za-z]{2,}", text)
    return len(text) > 200 and not any(w.lower() in COMMON for w in words)


_OCR: dict = {}


def ocr_lines(page) -> list[Line]:
    """A scanned page: read by the device layer's OCR (RapidOCR, on this machine). No font information."""
    key = (page.parent.name, page.number, page.parent.page_count)
    if page.parent.name and key in _OCR:                   # a second a page: each one is read once per run
        return _OCR[key]
    from PIL import Image
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)
    from phone_control.ocr import OCR
    pix = page.get_pixmap(dpi=150)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    W, H = page.rect.width, page.rect.height
    out = []
    for it in OCR().read(img):
        if it["text"].strip():
            out.append(Line(page.number + 1, (it["y"] - it["h"] / 2) * H, (it["y"] + it["h"] / 2) * H,
                            (it["x"] - it["w"] / 2) * W, (it["x"] + it["w"] / 2) * W, it["text"].strip()))
    _OCR[key] = out
    return out


def text_lines(page) -> list[Line]:
    """The text layer's lines, cut where a wide gap separates two pieces, with the height and look of their first
    words (a formula further on makes the whole line's box much taller)."""
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            piece, last = [], None
            for sp in [*ln["spans"], None]:
                wide = sp and last and sp["bbox"][0] - last["bbox"][2] > 1.5 * sp["size"]
                if (sp is None or wide) and piece:
                    text = INVISIBLE.sub("", "".join(s["text"] for s in piece)).replace("\xa0", " ").strip()
                    if text:
                        s = next((s for s in piece if re.search(r"\w", s["text"])), piece[0])
                        out.append(Line(
                            page.number + 1, s["bbox"][1], s["bbox"][3], s["bbox"][0],
                            piece[-1]["bbox"][2], text,
                            bool(s["flags"] & 16) or bool(re.search(r"bold|cmbx|bx\d", s["font"], re.I)),
                            round(s["size"], 1),
                            bool(s["flags"] & 8) or bool(re.search(r"mono|cour|cmtt|inconsolata", s["font"], re.I)),
                            high=ln["bbox"][1], low=ln["bbox"][3]))
                    piece = []
                if sp:
                    piece.append(sp)
                    last = sp if sp["text"].strip() else last
    return out


def rows(pieces: list[Line]) -> list[Line]:
    """Pieces standing side by side joined left to right ("1." and "(a) Find" are often separate pieces).
    The row's top is its first words' top, not that of a tall sum sign further right."""
    out: list[Line] = []
    for p in sorted(pieces, key=lambda p: (p.top, p.left)):
        r = out[-1] if out else None
        overlap = min(p.bottom, r.bottom) - max(p.top, r.top) if r else 0
        if r and overlap > .6 * max(p.bottom - p.top, r.bottom - r.top):
            first = r if p.left >= r.left else p
            pieces_ = sorted(r.pieces + [(p.left, p.text)], key=lambda x: x[0])
            out[-1] = Line(r.page, first.top, max(p.bottom, r.bottom), first.left, max(p.right, r.right),
                           " ".join(t for _, t in pieces_), first.bold, first.size, first.mono, pieces_,
                           min(r.high, p.high), max(r.low, p.low))
        else:
            out.append(Line(**{**p.__dict__, "pieces": [(p.left, p.text)]}))
    return out


def page_lines(page) -> list[Line]:
    return rows(ocr_lines(page) if needs_ocr(page) else text_lines(page))


PAGE_MARK = re.compile(r"^\W*(page\s*)?\d+\s*(of|/)\s*\d+|^\W*page\s*\d+\W*$|^[-–\s]*\d{1,3}[-–\s]*$"
                       r"|^date: \w+ \d|carnegie mellon|all rights reserved|©", re.I)
RUNNING_HEAD = re.compile(r"^\d{1,3}\s+[A-Z][A-Z0-9 ,.:'&()-]{8,}$|^[A-Z][A-Z0-9 ,.:'&()-]{8,}\s+\d{1,3}$")
BOILERPLATE = re.compile(r"terms of use|creative commons|opencourseware|all rights reserved", re.I)


def body(per: dict[int, list[Line]], heights: dict[int, float]) -> dict[int, list[Line]]:
    """Lines per page without page numbers, running heads and text repeated at the same height."""
    def edge(i, r):                                        # in the top 13% or the bottom 13% of the page
        return r.top < heights[i] * .13 or r.bottom > heights[i] * .87

    def shape(text):                                       # "2 EXAM 1" and "EXAM 1 3" are the same header
        return " ".join(sorted(re.sub(r"\d+", "#", text).split()))
    places: dict[str, list[tuple]] = defaultdict(list)     # (height, label) per page for every text near an edge
    for i, ls in per.items():
        for key, r in {shape(r.text): r for r in ls if edge(i, r) and len(r.text) >= 4}.items():
            places[key].append((r.top, getattr(apart(r) or label(r.text) or coded(r.text), "id", None)))

    def repeated(r):                                       # a stem said again on the next page sits elsewhere
        same = [lab for top, lab in places[shape(r.text)] if abs(top - r.top) < 6]
        if not (apart(r) or label(r.text) or coded(r.text)):
            return len(same) >= 2
        return len(same) >= 3 and len(set(same)) == 1      # "6.01 Final Exam 3": the course number, not a problem's

    def alone(i, r):                                       # "4" under an integral is no page number
        return not re.fullmatch(r"[-–\s\d]+", r.text) or not any(
            o is not r and o.top < r.bottom + 4 and o.bottom > r.top - 4 and o.left < r.right + 60
            and o.right > r.left - 60 for o in per[i])

    own = lambda r: r.bold and OWN_NAME.match(r.text)      # "HW 03 Q6" and "HW 04 Q2" over two pages

    def head(i, r):                                        # "1. (8 points)" on every page top is not a header
        return edge(i, r) and not own(r) and ((PAGE_MARK.search(r.text) and alone(i, r)) or RUNNING_HEAD.match(r.text)
                               or (len(r.text) >= 4 and repeated(r)))
    per = {i: [r for r in ls if not head(i, r)] for i, ls in per.items()}
    if len(per) > 2:
        same = lambda r: (round(r.top), re.sub(r"\d+", "#", r.text))
        seen: dict[tuple, int] = defaultdict(int)
        for ls in per.values():
            for r in ls:
                seen[same(r)] += 1
        per = {i: [r for r in ls if seen[same(r)] < len(per) * .6 or label(r.text) or own(r)] for i, ls in per.items()}
    for i, ls in per.items():                              # a scratch page between two problems belongs to neither
        k = next((k for k in range(max(0, len(ls) - 3), len(ls)) if len(ls[k].text) < (60 if ls[k].text[:7].lower() == "scratch" else 40) and AFTER.match(ls[k].text)
                  and (k == 0 or "scratch" in ls[k].text.lower())), len(ls))
        per[i] = ls[:k]
    for i, ls in per.items():                              # a license or credits page is not a continuation
        if BOILERPLATE.search(" ".join(r.text for r in ls)) and not any(label(r.text) for r in ls):
            per[i] = []
    return per


# ---------------------------------------------------------------- a whole document
@dataclass
class Mark:
    """One label found in the document."""
    lab: Label
    line: Line
    pos: float                      # page + share of the page height: one number that grows as you read on
    x: float
    inner: bool = False             # printed behind another label on the same row

    @property
    def start(self) -> list:
        return [self.line.page, round(self.line.top, 1)]


def apart(l: Line) -> Label | None:
    """A bold number at the margin and its source at the far right, "12 ○          review1 #4": the heading of a
    problem in a collection, whatever signs stand after the number."""
    texts = [text for _, text in l.pieces]
    m = re.fullmatch(r"(\d{1,3})(?:\s*[^\w\s.,:;()\[\]=+/-]\s*\d{0,3})*", texts[0]) if l.bold and len(texts) > 1 else None
    if not m or l.pieces[-1][0] - l.left < 250 or not re.match(r"[^\W\d_]", texts[-1]) or re.search(r"\w", "".join(texts[1:-1])):
        return None
    return Label("n", m[1], rest=" ".join(texts[1:]))


def marks(per: dict[int, list[Line]], heights: dict[int, float]) -> list[Mark]:
    sizes = [l.size for ls in per.values() for l in ls for _ in range(len(l.text) // 10 + 1) if l.size]
    normal = statistics.median(sizes) if sizes else None
    out = []
    for i, ls in sorted(per.items()):
        for l in ls:
            if l.mono:                                     # numbered code lines
                continue
            pos = i + l.top / heights[i]
            head = l.bold is None or (l.bold and l.size and l.size >= normal)     # None: read off a picture
            lab = apart(l) or label(l.text) or (titled(l.text) if l.bold else None) or (head and coded(l.text)) or None
            if lab and lab.kind != "c" and not lab.word and not lab.close and not lab.inner and lab.points is None \
                    and not (l.bold or (l.size and l.size > normal * 1.08)):
                lab = None                                 # a bare number is a label only when printed as a heading
            if lab and CONTINUED.match(lab.rest) and any(m.lab.id == lab.id and m.lab.kind == lab.kind for m in out):
                lab = None                                 # "Problem 2 (continued)" is no new problem
            if lab:
                out.append(Mark(lab, l, pos, l.left))
                if lab.inner:
                    out.append(Mark(lab.inner, l, pos + 1e-6, l.left + 1, True))
            for k, (x, text) in enumerate(l.pieces[1:], 1):   # "(a) ...      (b) ..." side by side
                side = label(text, True)
                if side and side.close and side.kind in "aA" and not (lab and lab.inner and k == 1) \
                        and not (lab and side.id == lab.id):
                    out.append(Mark(side, l, pos + k * 1e-5, x, True))
    return out


def _own_names(per, heights) -> list[list[Mark]]:
    """A book made by the study kit: a bold line over each problem says where it is from, "HW 03 Q1". These lines are
    the problems, whatever the numbers printed in the crops; one list per stretch of problems from the same source."""
    lines = [l for _, ls in sorted(per.items()) for l in ls if l.bold and l.size and len(l.pieces) < 2 and not label(l.text)]
    first = next((l for l in lines if (m := OWN_NAME.match(l.text)) and m["source"]), None)
    if not first:
        return []
    out: list = []
    for l in lines:
        if abs(l.size - first.size) > .05 or abs(l.left - first.left) > 1 or l.text.endswith("continued"):
            continue
        m = OWN_NAME.match(l.text)                         # "HW 03 Warm-Up" has no Q: all of it is the name
        last = out[-1][0].lab.rest if out else ""
        source, q = (m["source"] or "", m["q"]) if m else \
            (last, l.text[len(last):].strip()) if last and l.text.startswith(last + " ") else ("", l.text)
        if not out or out[-1][0].lab.rest != source:
            out.append([])
        out[-1].append(Mark(Label("x", q, rest=source), l, l.page + l.top / heights[l.page], l.left))
    return out


KEY = ("problem", "question", "exercise", "checkpoint", "activity")


def runs(group: list[Mark]) -> list[list[Mark]]:
    """Split labels that look alike into runs that count up. Each label joins the run it continues; where two
    would do, the one printed at the same indent and in the same type, then the latest."""
    done: list[list[Mark]] = []
    if len(group) > 2 and group[0].lab.word in KEY and len({m.lab.id for m in group}) == len(group) \
            and len({(m.line.bold, m.line.size) for m in group}) == 1:
        return [list(group)]                               # "Problem 1, 16, 12, 4": a selection in its own order
    for m in group:
        best = None
        if m.lab.word in KEY and m.lab.kind == "n" and done and m.lab.id not in ("0", "1") \
                and m.lab.id == done[-1][-1].lab.id and m.line.page == done[-1][-1].line.page + 1:
            continue                                       # "Question 2 / a-g", next page "Question 2 / h-m"
        for r in reversed(done):
            last = r[-1]
            if m.lab.kind == "n.n":
                (a, i), (b, j) = number(last.lab), number(m.lab)
                step = 1 if (b == a and j == i + 1) or (b > a and j <= 1) else .5 if (b == a and j > i) or b > a else 0
            else:
                way, at = r_value(r)
                step = 1 if values(m.lab).get(way) == at + 1 else 0
                if not step and m.lab.word in KEY and m.lab.kind == "n" and int(m.lab.id) > at:
                    step = .5                              # "Problem 3", "Problem 7": a selection from a book
                elif not step and values(m.lab).get(way) == at + 2 and abs(m.x - last.x) < 14:
                    step = .3                              # one label was not read (a scan)
            if not step:
                continue
            cost = (1 - step) * 4 + (0 if m.lab.word or m.lab.kind == "n.n" or m.inner or last.inner else min(abs(m.x - last.x) / 12, 5))
            cost += (m.line.bold != last.line.bold) * 1.5
            if m.line.size and last.line.size:
                cost += min(abs(m.line.size - last.line.size), 3)
            if cost < 5 and (best is None or cost < best[0] - .5):
                best = (cost, r)
        one = 1 in values(m.lab).values()
        first = one or m.lab.id == "0" or m.lab.word in KEY or m.lab.kind == "n.n"
        if best and not (one and best[0] > 3):
            best[1].append(m)
        elif first:
            done.append([m])
    return done


def r_value(run: list[Mark]) -> tuple[str, int]:
    """How a run counts ("n", "letter", "roman") and where it has got to."""
    first = values(run[0].lab)
    way = "n" if "n" in first else next((w for w, v in first.items() if v == 1), "letter")
    return way, values(run[-1].lab)[way]


SPELLED = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()
COVER_COUNT = re.compile(r"(?:there are|contains|consists? of|has|have|comprises)\s+(?:a total of\s+)?"
                         r"(\w+)\s+(?:\w+\s+){0,2}(?:problems|questions|exercises)\b", re.I)
COVER_TOTAL = re.compile(r"out of(?: a total of)?\s+(\d{2,3})\b(?!\s*%)|\btotal(?:\s+(?:points?|score|marks|of))*\W{0,3}"
                         r"(\d{2,3})\b(?!\s*%)|(\d{2,3})\s+(?:total\s+)?(?:points|marks)\s+(?:in\s+)?total"
                         r"|(?:exam|test|midterm|final|quiz|assignment|homework)\s+(?:is|has|contains|totals)"
                         r"(?:\s+worth)?(?:\s+a total of)?\s+(\d{2,3})\s+(?:points|marks)", re.I)
ANSWERS = re.compile(r"^.{0,30}\b(answers?(?: key)?|solutions?)\W*$|^\W*(answers?|solutions?|answer key)\b|答案", re.I)
AFTER = re.compile(r"^\W*(scratch|extra|blank|reference|appendi|formula|axioms?|postulates?|useful|table of|"
                   r"common |list of|this page|additional (?:space|paper)|library|(?:do not|don't) write|end of)"
                   r"|^.{0,30}\bscratch (?:paper|work|page|space)\W*$", re.I)


def cover_facts(per: dict[int, list[Line]]) -> tuple[int | None, float | None]:
    """How many problems and points the first two pages promise."""
    pages = sorted(per)[:2]
    text = "\n".join(l.text for i in pages for l in per[i])
    count = total = None
    for m in COVER_COUNT.finditer(text):
        w = m[1].lower()
        count = int(w) if w.isdigit() else SPELLED.index(w) if w in SPELLED else None
        if count:
            break
    found = [float(next(g for g in m.groups() if g)) for m in COVER_TOTAL.finditer(text)]
    for line in text.splitlines():                         # the score table: "Points 20 20 20 60"
        nums = [float(n) for n in re.findall(r"(?<![\d.])\d{1,3}(?:\.\d+)?(?![\d.])", line)]
        if len(nums) > 2 and sum(nums[:-1]) == nums[-1] >= 10 and nums[1] != nums[0] + 1 and not re.search(r"[=+]", line):
            found = [nums[-1]]
            break
    if found:
        total = max(found)                                 # "Problem 1 out of 25 ... Total 200"
    return count, total


def outline(per: dict[int, list[Line]], heights: dict[int, float]) -> dict:
    """The problems of one document (see the top of this file). PER: body lines by page, HEIGHTS: page heights."""
    stop = max((i for i, ls in per.items() if ls), default=0) + 1
    found = marks(per, heights)
    count, total = cover_facts(per)
    own = _own_names(per, heights)
    sections = own or _tops(found, stop, total, count, per)
    if not sections:
        return {"problems": [], "total": total, "why": [NONE_FOUND]}
    why = []
    tops = [m for run in sections for m in run]
    names = [run[0].lab.rest for run in own] or _names(sections, per)
    lead = None if own else _lead(found, tops[0], per, heights)
    extra = [] if own else [m for m in _extras(per, heights) if m.pos > tops[0].pos or m.lab.id.lower().startswith("warm")]
    if all(apart(m.line) for m in tops):                   # every problem of a collection has its own number
        extra = []
    if lead and not any(m.pos < tops[0].pos for m in extra):
        extra.append(lead)
    usage = _usage(found, tops, stop)
    where = {id(m): names[k] for k, run in enumerate(sections) for m in run}
    tops = sorted(tops + extra, key=lambda m: m.pos)
    problems, parted = [], []
    for m, nxt in zip(tops, tops[1:] + [None]):
        end = nxt.pos if nxt else stop
        parts = _parts(m, [x for x in found if m.pos < x.pos < end and x not in tops], usage)
        parted.append(parts)
        worth = m.lab.points if m.lab.points is not None else _stem_points(m, parts[0] if parts else nxt, per)
        if parts and any(x.lab.points is None for x in parts):     # "... Prove it. [8 points]" at the end of a part
            late = [_stem_points(x, y, per) if x.lab.points is None else x.lab.points
                    for x, y in zip(parts, parts[1:] + [nxt])]
            if None not in late and (worth is None or abs(sum(late) - worth) < .01):
                for x, n in zip(parts, late):
                    x.lab.points = n
        if worth is None and parts and all(x.lab.points is not None for x in parts):
            worth = sum(x.lab.points for x in parts if not x.lab.bonus)
        p = {"q": m.lab.id, "points": worth, "start": m.start, "end": None,
             "parts": [{"q": x.lab.id, "start": x.start,
                        **({"points": x.lab.points} if x.lab.points is not None else {}),
                        **({"bonus": True} if x.lab.bonus else {})} for x in parts], "why": []}
        if len(sections) > 1:
            p["section"] = where.get(id(m)) or (problems[-1]["section"] if problems else names[0])
        problems.append(p)
    _ends(problems, per, heights)
    _doubts(problems, parted, [] if own else sections, why, total, count, found, tops, per)
    return {"problems": problems, "total": total, "why": why}


def _nested(r: list[Mark], group: list[list[Mark]]) -> bool:
    """R is a list inside an item of another run: that run started before it and goes on after it began,
    or R is printed at a different indent."""
    def off(o):
        dx = r[0].x - o[0].x
        return not r[0].lab.word and (dx > 14 or (dx < -14 and o[-1].line.page == r[0].line.page))
    return any(o is not r and o[0].pos < r[0].pos and (o[-1].pos > r[0].pos or off(o)) for o in group)


COVER = re.compile(r"\b(name|instructions?|calculators?|closed[- ]book|andrew ?id|time limit|minutes|cheat ?sheet"
                   r"|do not open|show (?:all )?your work|score|good luck|this (?:exam|homework|test|quiz|assignment))\b", re.I)


def _is_cover(run: list[Mark], nxt: list[Mark], per) -> bool:
    """The numbered instructions on an exam's front page (another numbering starts over on a later page), or a
    table of contents (one line each, and the same numbers come again)."""
    if len(run) > 2 and [m.lab.id for m in run] == [m.lab.id for m in nxt][:len(run)] and all(
            b.line.top - a.line.top < 1.8 * (a.line.bottom - a.line.top) and a.line.page == b.line.page
            for a, b in zip(run, run[1:])):
        return True
    page = run[0].line.page
    if sum(m.lab.points is not None for m in run) > len(run) / 2:
        return False                                       # instructions are worth nothing
    return page <= 2 and run[-1].line.page == page and nxt[0].line.page > page \
        and bool(COVER.search(" ".join(l.text for l in per[page])))


def _tops(found: list[Mark], stop: float, total, count, per) -> list[list[Mark]]:
    """The run that is the problem level; several runs when the numbering starts over in each section."""
    family = defaultdict(list)
    for m in found:
        if m.lab.word == "part" or m.inner:
            continue
        kind, word, open_, close = m.lab.look
        if kind == "c":
            continue
        if kind == "n" or kind == "n.n" or (kind == "A" and close and not m.lab.open):
            family[m.lab.look].append(m)
    scored = []
    codes = [Mark(coded(m.line.text), m.line, m.pos, m.x) for m in found       # "CT1, CT2, FR1, FR2": every code
             if not m.inner and m.line.bold is not False and coded(m.line.text)]          # counts up from 1
    at: dict = {}
    for m in list(codes):
        code, n = number(m.lab)
        if n != at.get(code, 0) + 1:
            if m.line.bold is None:                        # a page that is a picture: perhaps no heading at all
                codes.remove(m)
                continue
            codes = []
            break
        at[code] = n
    if len(codes) > 1:
        scored.append((1.2 + (stop - codes[0].pos) / max(stop - 1, 1), [codes]))
    for look, group in family.items():
        ids = [int(m.lab.id) for m in group] if look == ("n", "", "", "") else []
        if len(ids) > 5 and ids[0] > 1 and ids == list(range(ids[0], ids[0] + len(ids))):
            scored.append((.7 + (stop - group[0].pos) / max(stop - 1, 1), [group]))      # the second half of a collection
        rs = [r for r in runs(group) if len(r) > 1 or look[1] in KEY or r[0].lab.points is not None or len(group) == 1]
        while len(rs) > 1 and _is_cover(rs[0], rs[1], per):
            rs.pop(0)
        rs = [r for r in rs if not _nested(r, rs)]
        rs = [r for k, r in enumerate(rs) if not k or not _not_problems(_between(rs[k - 1][-1], r[0], per))]
        if not rs or (look[0] == "A" and max(map(len, rs)) < 2):
            continue
        members = [m for r in rs for m in r]
        pts = [m.lab.points for m in members]
        score = (stop - rs[0][0].pos) / max(stop - 1, 1) - min(.1 * (len(rs) - 1), .25) + .04 * min(len(members), 6)
        score += (.5 if look[1] in KEY and len(members) > 1 else .15 if look[1] in KEY else 0) - .3 * (look[0] == "A")
        score += .1 * bool(members[0].line.bold) + .15 * sum(p is not None for p in pts) / len(pts)
        score -= .3 * (len(members) > 1 and look[0] == "n" and rs[0][0].lab.id not in ("0", "1"))
        if look[0] == "n.n" and look[1] not in KEY:        # "1.2" is a part when there is a problem 1 over it
            style = look[2] == "1A-1"                      # "3A-1": a textbook's own way to number problems
            over = set() if style else {m.lab.id for m in found if m.lab.kind == "n" and m.lab.word != "part" and m.pos < members[-1].pos}
            score -= .25 * (not style) + (sum(str(number(m.lab)[0][0]) in over for m in members) > len(members) / 2)
        if None not in pts and total and abs(sum(pts) - total) < .01:
            score += .5
        if count and count == len(members):
            score += .3
        scored.append((score, rs))
    for a, one in list(scored):                            # "Exercise 8.1, 8.2", then "Problem 8.1, 8.2": all of them
        for b, two in list(scored):
            words = one[0][0].lab.word, two[0][0].lab.word
            if words[0] != words[1] and set(words) <= {*KEY} and one[-1][-1].pos < two[0][0].pos:
                scored.append((max(a, b) + .2, one + two))
    return max(scored, key=lambda t: t[0])[1] if scored else []


def _between(a: Mark | None, b: Mark, per) -> list[Line]:
    """The lines after label A (or from the start) down to label B."""
    first = a.line.page if a else 1
    return [l for i in range(first, b.line.page + 1) for l in per.get(i, [])
            if (not a or i > a.line.page or l.top > a.line.top + 1) and (i < b.line.page or l.top < b.line.top - 1)]


def _not_problems(lines: list[Line]) -> bool:
    """The numbered list that follows is a reference list or an answer key, by the title over it."""
    return any(AFTER.match(l.text) or ANSWERS.search(l.text) for l in lines[-4:] if len(l.text) < 70)


def _names(sections, per) -> list[str]:
    """What each section is called: the title over its first problem, else "Part 1", "Part 2"."""
    out = []
    kinds = [run[0].lab.word.capitalize() for run in sections]
    if len(set(kinds)) == len(kinds) > 1:                  # "Exercise 8.1, 8.2" and then "Problem 8.1, 8.2"
        return kinds
    for k, run in enumerate(sections):
        lines = _between(sections[k - 1][-1] if k else None, run[0], per)
        title = [l for l in lines if len(l.text) < 60 and SECTION.match(l.text)] or [
            l for l in lines[-2:] if len(l.text) < 60 and l.bold and re.match(r"[A-Z]", l.text)]
        head = re.split(r"\s*[(:.–—]|\s/", title[-1].text)[0].strip() if title else ""
        out.append(head if head and head not in out else f"Part {k + 1}")
    return out


SECTION = re.compile(r"^\W*(part|section|chapter|unit|week|rec(?:itation)?|exam|midterm|final|homework|quiz|practice)\b"
                     r"\s*#?\s*[\w.]{0,6}(?=\s*$|\s*[:.(|/·–—-]|\s+[A-Z][a-z])", re.I)


def _extras(per, heights) -> list[Mark]:
    """Problems with a name instead of a number: "Warm-Up", "Bonus (5 points)"."""
    out = []
    for i, ls in sorted(per.items()):
        for l in ls:
            m = UNNUMBERED.match(l.text)
            if m and (l.bold or l.text[m.end():].strip()):
                rest = l.text[m.end():]
                out.append(Mark(Label("x", re.sub(r"\s+", " ", m[1]), points=points(rest[:80]), rest=rest), l,
                                i + l.top / heights[i], l.left))
    return out


def _lead(found, first: Mark, per, heights) -> Mark | None:
    """Parts (a) (b) before the first numbered problem, under a heading of their own, are a problem too."""
    before = [m for m in found if m.lab.kind == "a" and int(first.pos) - .01 < m.pos < first.pos]
    groups = defaultdict(list)
    for m in before:
        groups[m.lab.look].append(m)
    for g in groups.values():
        for r in runs(g):
            if len(r) < 2 or r[0].lab.id not in ("a", "i"):
                continue
            above = [l for l in per[r[0].line.page] if r[0].line.top - 120 < l.top < r[0].line.top]
            head = next((l for l in reversed(above) if re.match(r"[A-Z][\w-]*(?:[.:](?:\s|$)|(?:\s+\S+){0,2}$)", l.text)), None)
            if head:
                name = re.sub(r"[^\w-]", "", head.text.split()[0])
                return Mark(Label("x", name, points=points(head.text)), head,
                            head.page + head.top / heights[head.page], head.left)
    return None


def _usage(found, chosen, stop):
    """How often each look counts up inside the problems: the part level looks the same all through a paper."""
    use = defaultdict(int)
    edges = [m.pos for m in chosen] + [stop]
    for a, b in zip(edges, edges[1:]):
        group = defaultdict(list)
        for m in found:
            if a < m.pos < b and m not in chosen:
                group[m.lab.look].append(m)
        for look, g in group.items():
            use[look] += any(len(r) > 1 for r in runs(g))
    return use


def _choices(run: list[Mark]) -> bool:
    """"A. ... B. ... C. ..." on rows that follow each other: the options of a question, or lines to fill in."""
    return len(run) > 2 and run[0].lab.kind == "A" and not run[0].lab.word and all(
        a.line.page == b.line.page and b.line.top - a.line.top < 2.2 * (a.line.bottom - a.line.top)
        for a, b in zip(run, run[1:]))


def _parts(top: Mark, inside: list[Mark], usage) -> list[Mark]:
    group = defaultdict(list)
    for m in inside:
        if m.lab.kind == "n.n":
            if str(number(m.lab)[0][0]) == top.lab.id or top.lab.id == number(m.lab)[0][1]:
                group[("n.n", m.lab.word)].append(m)
        elif not (m.lab.look == top.lab.look):
            group[m.lab.look].append(m)
    options = []
    for look, g in group.items():
        for r in runs(g):
            if _choices(r):
                continue
            if (len(r) > 1 and 1 in values(r[0].lab).values()) or look[0] == "n.n":
                options.append(r)
    best, top_score = [], None
    for r in options:
        nested = any(o is not r and any(m.pos < r[0].pos for m in o) and any(m.pos > r[0].pos for m in o)
                     for o in options) or r[0].lab.id.lower() == "i" and any(      # "(a) (b)", and in (b) "(i) (ii)"
                         o[0].lab.kind == "a" and o[0].lab.id == "a" and o[-1].pos < r[0].pos for o in options)
        look = r[0].lab.look
        s = (10 if look[0] == "n.n" else 0) + (3 if look[1] in ("part", "task") else 0) - 6 * nested
        s += usage.get(look, 0) * .5 + min(len(r), 6) * .1 - (r[0].pos - top.pos)
        if top_score is None or s > top_score:
            best, top_score = r, s
    if best and best[0].lab.kind in "aA":                  # "(F)" and then "(g)": one slip of the shift key
        for m in inside:
            if m.pos > best[-1].pos and m.lab.kind in "aA" and m.lab.kind != best[0].lab.kind and not m.lab.word \
                    and m.line.size == best[-1].line.size and abs(m.x - best[-1].x) < 9 \
                    and ord(m.lab.id.lower()[0]) == ord(best[-1].lab.id.lower()[0]) + 1:
                best = best + [m]
    return best


def _stem_points(m: Mark, nxt: Mark | None, per) -> float | None:
    """Points printed later in the stem: "(10 points)" at the end of the question."""
    lines = _between(m, nxt, per) if nxt else [l for l in per.get(m.line.page, []) if l.top > m.line.top + 1]
    for l in lines[:12]:
        if label(l.text) is None:
            hit = re.search(r"[(\[]\s*(\d+)\s*(?:pts?|points?|marks?)\b", l.text, re.I)
            if hit:
                return float(hit[1])
    return None


def _doubts(problems, parted, sections, why, total, count, found, tops, per) -> None:
    """Reasons not to trust the result, in Chinese, each naming the problem and the page to look at."""
    say = lambda x: str(int(x)) if float(x).is_integer() else str(x)
    numbered = [p for p in problems if re.search(r"\d", p["q"])]
    for run in sections:
        if run[0].lab.kind == "A":
            why.append("没有数字题号，按字母分的题")
            continue
        if run[0].lab.kind == "n" and run[0].lab.id not in ("0", "1"):
            why.append(f"第一题是第 {run[0].lab.id} 题（第 {run[0].line.page} 页），前面的可能漏了")
        if [number(m.lab) for m in run] != sorted(number(m.lab) for m in run):
            continue                                       # a selection in an order of its own
        for a, b in zip(run, run[1:]):
            (g, i), (h, j) = number(a.lab), number(b.lab)
            if (g == h and j > i + 1) or (g != h and j > 1):
                p = next((p for p, m in zip(problems, tops) if m is a), None)     # the ones between may hide in A
                if p and b.line.page > a.line.page and not p.get("mixed"):
                    p["mixed"] = [a.line.page + 1, 0]
            if (g == h and j != i + 1) or (g != h and j > 1):
                why.append(f"题号从 {a.lab.id} 跳到 {b.lab.id}（第 {b.line.page} 页）")
    if len(sections) == 1 and count and count != len(numbered):
        why.append(f"封面说有 {count} 题，认出 {len(numbered)} 题")
    if len(numbered) == 1 and (len(per) > 2 or sum(map(len, per.values())) > 60):
        why.append(f"整份 {len(per)} 页只认出 1 题")
    unknown = [p["q"] for p in numbered if p["points"] is None]
    got = sum(p["points"] or 0 for p in numbered)
    if total and len(sections) == 1 and len(unknown) < len(numbered) / 2:
        if not unknown and abs(got - total) > .01:
            why.append(f"各题分数加起来是 {say(got)}，封面总分是 {say(total)}")
        elif unknown and got >= total:
            why.append(f"第 {'、'.join(unknown)} 题没有分数，其余的加起来已经是 {say(got)}，封面总分是 {say(total)}")
    for k, (p, m) in enumerate(zip(problems, tops)):
        parts = parted[k]
        if parts:
            way, _ = r_value(parts[:1])
            for a, b in zip([None] + parts, parts):
                if values(b.lab)[way] != (values(a.lab)[way] if a else 0) + 1:
                    p["why"].append(f"小问从 {a.lab.id if a else '头'} 跳到 {b.lab.id}（第 {b.line.page} 页）")
        pts = [x.lab.points for x in parts if not x.lab.bonus]
        if not p["points"] and pts and None in pts and len(set(pts)) > 1:
            p["why"].append("有的小问没读到分数")
        if p["points"] and pts and None not in pts and abs(sum(pts) - p["points"]) > .01:
            p["why"].append(f"小问分数加起来是 {say(sum(pts))}，这题是 {say(p['points'])} 分")
        end = tops[k + 1].pos if k + 1 < len(tops) else 1e9
        again = [x for x in found if m.pos < x.pos < end and x not in tops and not x.inner
                 and x.lab.look == m.lab.look and abs(x.x - m.x) < 6 and x.line.bold == m.line.bold]
        if again and not p["parts"]:
            p["why"].append(f"这题里还有长得像题号的 {again[0].lab.id}（第 {again[0].line.page} 页）")
        twice = [x for x in found if parts and parts[-1].pos < x.pos < end and x.lab.look == parts[0].lab.look
                 and x.lab.id == parts[0].lab.id and abs(x.x - parts[0].x) < 6 and x.line.size == parts[0].line.size]
        if twice:
            p["why"].append(f"小问又从 {twice[0].lab.id} 数起（第 {twice[0].line.page} 页），后面那几问没有算进来")
    normal = statistics.median([l.size for ls in per.values() for l in ls if l.size] or [0])
    for k, (p, m) in enumerate(zip(problems, tops)):       # headings worth points that are nobody's label
        inside = _between(m, tops[k + 1], per) if k + 1 < len(tops) else \
            [l for i in range(m.line.page, m.line.page + 40) for l in per.get(i, []) if i > m.line.page or l.top > m.line.top + 1]
        odd = next((l for up, l in zip([None] + inside, inside) if (not up or up.page != l.page      # with space over it
                    or l.top - up.bottom > .7 * (l.bottom - l.top)) and l.bold and l.size and l.size >= normal and len(l.text) < 90
                    and re.search(r"[\[(][^\])]*\d\s*(?:pts?|points?)\b", l.text, re.I) and not label(l.text) and not coded(l.text)
                    and (l.top, l.page) != (m.line.top, m.line.page)), None)
        if odd:
            p["mixed"] = min(p.get("mixed") or [odd.page, 1e4], [odd.page, round(odd.top, 1)])
            p["why"].append(f"这题里还有带分数的标题“{odd.text[:30]}”（第 {odd.page} 页）")
    spans = [p["end"][0] - p["start"][0] for p in problems]
    if len(spans) > 2 and spans[-1] >= 3 and spans[-1] > 2 * max(spans[:-1]):
        problems[-1]["why"].append(f"最后一题占了 {spans[-1] + 1} 页，后面可能混进了别的内容")


REFERENCE = re.compile(r"\b(reference|interfaces?|library functions?|characteristics|bonus)\b", re.I)


def _runs_on(before: list[Line], page: list[Line], height: float) -> bool:
    """The text of a full page goes on at the top of the next: no title there (larger, bold, in capitals, or the
    same words that head the page before), no "Question" whose number could not be read."""
    first, usual = page[0], statistics.median([l.size for l in before if l.size] or [0])
    if max((l.low for l in before), default=0) < height * .8 or re.match(r"\W*(question|problem|exercise)\b", first.text, re.I):
        return False
    if re.match(r"(solution|answer|proof)\b", first.text, re.I):
        return True
    return not (first.bold or usual and (first.size or 0) > usual * 1.1 or first.text.isupper()
                or len(first.text) > 12 and before[0].text[:10] == first.text[:10])


def _ends(problems, per, heights):
    """Each problem ends where the next starts; the last one where its own content ends."""
    for p, q in zip(problems, problems[1:]):
        p["end"] = q["start"]
    if problems:
        p = problems[-1]
        page = max([p["start"][0]] + [x["start"][0] for x in p["parts"]])
        for i in sorted(per):
            if i <= page or not per[i]:
                continue
            if AFTER.match(per[i][0].text):
                break
            if len(per[i]) > 8 and REFERENCE.search(per[i][0].text):
                break
            if len(per[i]) > 8 and not _runs_on(per[page], per[i], heights[page]):
                p["why"].append(f"最后一题后面，第 {i} 页还有内容没有算进来")
                break
            page = i
        p["end"] = [page, round(max((l.low for l in per.get(page, [])), default=heights[page]) + 3, 1)]


# ---------------------------------------------------------------- a PDF file
def read(doc) -> tuple[dict[int, list[Line]], dict[int, float]]:
    """Body lines and heights of an open PDF, by page."""
    heights = {i: p.rect.height for i, p in enumerate(doc, 1)}
    return body({i: page_lines(p) for i, p in enumerate(doc, 1)}, heights), heights


KEPT = Path(__file__).resolve().parent / "runs" / "outlines"


def _mark(found: dict) -> str:
    """Tells an untouched list from one corrected by hand, and one made by older code from a current one."""
    code = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:8]
    body_ = json.dumps([found["problems"], found["total"], found["why"]], ensure_ascii=False, sort_keys=True)
    return code + ":" + hashlib.sha256(body_.encode()).hexdigest()[:8]


def kept_at(path) -> Path:
    """Where the problem list of a PDF is kept: by content, so a copy of the PDF elsewhere has the same list."""
    path = Path(path)
    return KEPT / f"{path.stem[:60]}-{hashlib.sha256(path.read_bytes()).hexdigest()[:10]}.json"


def of_pdf(path) -> dict:
    """The problem list of a PDF. It is kept as a JSON file; when that file was corrected by hand, it is the
    answer from then on, for every feature."""
    import pymupdf as fitz
    kept = kept_at(path)
    if kept.exists():
        found = json.loads(kept.read_text(encoding="utf-8"))
        code, _, content = found.pop("made", ":").partition(":")
        now = _mark({"total": None, "why": [], **found}).split(":")
        if content != now[1]:
            return _filled(found)
        if code == now[0]:
            return found
    with fitz.open(path) as doc:
        found = outline(*read(doc))
    save(found, kept)
    return found


def _filled(found: dict) -> dict:
    """A list written by hand may leave out what follows from the rest."""
    ps = found["problems"]
    for p, q in zip(ps, ps[1:] + [None]):
        p.setdefault("points", None); p.setdefault("parts", []); p.setdefault("why", [])
        if not p.get("end"):
            p["end"] = q["start"] if q else [p["start"][0], 1e4]
    return {"total": None, "why": [], **found, "problems": ps}


def save(found: dict, path) -> None:
    """One problem per line, so that a wrong one is easy to correct by hand."""
    rows_ = ",\n  ".join(json.dumps(p, ensure_ascii=False) for p in found["problems"])
    rest = {"total": found["total"], "why": found["why"], "made": _mark(found)}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"problems": [\n  ' + rows_ + "\n ],\n " + json.dumps(rest, ensure_ascii=False)[1:] + "\n",
                    encoding="utf-8")
