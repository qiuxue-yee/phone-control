"""Which page of which notebook is on the screen, and which problem a circle is on.

Two kinds of pages are kept in study/runs/pages/<notebook>/:

    original-N.pdf, index.json    the PDFs imported into the notebook, clean, from its Goodnotes backup on Google Drive,
                                  with their problem lists (outline.py) and where to cut each problem; original-N.npz
                                  is what the picture comparison needs of every page
    seen/<id>.webp, <id>.json     pages stitched from the screen while studying, with their text, for notebooks
                                  without a backup yet

`refresh()` fills the first kind. It runs in a process of its own (python pages.py), so that reading backups never
slows down the picture: at the start of a session and every few minutes; an unchanged backup is not read again. Without
Google Drive the pages kept from last time are used. Nothing here ever stops a session: what cannot be read or
written is left out, with one line in the log.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(ROOT.parent), str(ROOT), str(ROOT / "kit")) if p not in sys.path]

import outline  # noqa: E402
from paper import RUNS, part_name, printed, render  # noqa: E402

HOME = RUNS / "pages"
MADE = hashlib.sha256(b"".join((ROOT / f).read_bytes() for f in ("pages.py", "outline.py", "kit/studypdf.py"))
                      ).hexdigest()[:12]                     # other code finds other problems: every index is made again
LONG = 6                                # pages without a new label: no problem goes on for so long
BOOK = 20                               # pages: what goes on for longer is a chapter, and the PDF a textbook
TITLE = re.compile(r"\b(?:lecture|class|course)\s+notes\b|\btextbook\b|讲义|教材", re.I)
EVERY = 180                             # seconds between two looks for new backups
WORD = re.compile(r"[a-z]{3,}|\d{2,}|[\u4e00-\u9fff]")


def words(text: str) -> set[str]:
    return set(WORD.findall(text.lower()))


def alike(a: set, b: set) -> float:
    return len(a & b) / max(1, len(a | b))


def folder_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:80] or "_"


def put(path: Path, data) -> None:
    """Write whole or not at all: a pulled cable or a full disk leaves the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.write_bytes(data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8"))
    os.replace(new, path)


# ---------------------------------------------------------------- originals: from the backups to the disk
def describe(pdf: Path) -> dict:
    """What a circle on this PDF needs: its problems, the crops of each, and the words of every page."""
    import pymupdf as fitz
    import studypdf

    from capture import Locator

    found = outline.of_pdf(pdf)
    cuts = {}
    for p in studypdf.segments(pdf):
        cuts.setdefault((p["section"], p["num"]), []).append([list(x) for sub in p["subs"] for x in sub])
    problems = []
    with fitz.open(pdf) as doc:
        if not pdf.with_suffix(".npz").exists():
            points = io.BytesIO()
            Locator(doc).save(points)
            put(pdf.with_suffix(".npz"), points.getvalue())
        lines = {n: outline.page_lines(page) for n, page in enumerate(doc, 1)}
        numbers = printed(doc)
        chapters = any(chapter(p, [], lines) for p in found["problems"])
        todo = []
        for p in found["problems"]:
            pieces = cuts.get((p.get("section", ""), p["q"]))
            pieces = pieces.pop(0) if pieces else []
            todo += chapters and chapter(p, pieces, lines, 0) or [(p, pieces)]
        for (p, _), (after, _) in zip(todo, todo[1:]):     # "Recitation 16 / Q1" over a problem is its own title
            above = title_over(after["start"], lines.get(after["start"][0], []))
            if above:
                after["start"] = [after["start"][0], round(above - 1, 1)]
        for k, (p, pieces) in enumerate(todo):
            if k + 1 < len(todo):
                n, y = todo[k + 1][0]["start"]
                pieces = [[i, a, min(b, y) if i == n and a < y else b] for i, a, b in pieces]
            text = " ".join(line.text for n, a, b in pieces for line in lines[n] if a <= line.top < b)
            own = {n for n, *_ in pieces}
            refs = {numbers.get(int(n)) for n in re.findall(r"\bpage\s+(\d+)\b(?!\s*(?:/|of\s+\d))", text, re.I)}
            label = max([p["start"][0]] + [x["start"][0] for x in p["parts"]])
            if not p.get("mixed") and p["end"][0] - label > LONG:
                p["mixed"] = p["start"]                    # a chapter of lecture notes, not a problem
            problems.append({"name": p.get("name") or part_name(p), "start": p["start"], "end": p["end"], "cuts": pieces,
                             "parts": [[part_name(p, x["q"]), x["start"]] for x in p["parts"]],
                             "refs": sorted(refs - own - {None}), "mixed": p.get("mixed")})
        if TITLE.search(" ".join(x.text for x in lines[1][:3])) or any(p["end"][0] - p["start"][0] > BOOK for p in problems):
            problems = []                                  # numbers in there are sections and theorems: send the page
        # pages that are no problem's: scratch paper, a formula sheet, anything with text after the last problem
        last = problems[-1]["end"][0] if problems else 0
        body, _ = outline.read(doc)
        loose = [n for n in lines if (body.get(n) and outline.AFTER.match(body[n][0].text))
                 or (not body.get(n) and any(outline.AFTER.match(x.text) for x in lines[n]))
                 or (n > last and sum(len(x.text.split()) for x in lines[n]) > 12)]
    return {"file": pdf.name, "problems": problems, "loose": loose, "sure": not found["why"],
            "words": [sorted(words(" ".join(x.text for x in lines[n]))) for n in sorted(lines)]}


def title_over(start, lines) -> float | None:
    """The top of the title lines that stand over a problem, apart from the text above them."""
    top, above = start[1], sorted((x for x in lines if x.top < start[1] - 2), key=lambda x: -x.top)
    block = []
    for x in above:
        if top - x.bottom > 30 or len(x.text) > 90 or len(block) == 5:
            break
        block.append(x)
        top = x.top
    gap = top - above[len(block)].bottom if len(above) > len(block) else 0
    return top if block and gap > 30 and any(x.bold or outline.SECTION.match(x.text) for x in block) and not any(outline.label(x.text) for x in block) else None


def chapter(p: dict, pieces: list, lines: dict, least: int = 2) -> list:
    """"9 Order and Euler" over 9.1, 9.2 ... that have (a), (b) of their own and nothing in common but the title: each
    is a problem by itself, with the pieces its own text is on. Empty when P is one problem, as when fewer than LEAST
    have parts of their own (in a PDF with one such chapter the others are chapters too)."""
    parts = p["parts"]
    if p["points"] or p.get("mixed") or len(parts) < 2 or not all(re.fullmatch(r"\d+\.\d+", x["q"]) for x in parts):
        return []
    starts = [tuple(x["start"]) for x in parts] + [tuple(p["end"])]
    text = [((n, x.top), outline.label(x.text), x.size) for n in range(p["start"][0], p["end"][0] + 1) for x in lines.get(n, [])]
    lettered = lambda lab: lab and "a" in (lab.id, lab.inner.id if lab.inner else "")
    own = sum(any(a <= at < b and lettered(lab) for at, lab, _ in text) for a, b in zip(starts, starts[1:]))
    title = next((size for at, _, size in text if list(at) == p["start"] or round(at[1], 1) == p["start"][1]), None)
    if own < least or any(tuple(p["start"]) < (at[0], round(at[1], 1)) < starts[0] and size != title for at, _, size in text):
        return []
    out = []
    for x, a, b in zip(parts, starts, starts[1:]):
        mine = []
        for n, y0, y1 in pieces:
            if (n, y0) <= a < (n, y1) or (mine and not any((n, y0) <= s < (n, y1) for s in starts[:-1])):
                mine.append([n, y0, y1])
            elif mine:
                break
        out.append(({"name": part_name(p, x["q"]), "start": list(a), "end": list(b), "parts": []}, mine))
    return out


def refresh(root: Path = HOME, where=None) -> int:
    """Bring ROOT up to date with the backups; returns how many notebooks were read."""
    import pymupdf as fitz

    import goodnotes

    files = []
    for place in goodnotes.folders(wait=0) if where is None else where:
        for f in place.rglob("*.goodnotes"):
            try:
                files.append((f.stat().st_mtime, f.stat().st_size, f))
            except OSError:
                pass
    done, taken = 0, set()
    for mtime, size, f in sorted(files, reverse=True):     # the notebook of today first
        folder = root / folder_name(f.stem)
        if folder.name.casefold() in taken:                # the same name in another folder
            folder = root / folder_name(f"{f.stem} ({f.parent.name})")
        if folder.name.casefold() in taken:
            continue
        taken.add(folder.name.casefold())
        try:
            old = json.loads((folder / "index.json").read_text(encoding="utf-8"))
            if old["made"] == MADE and old["stamp"] == [mtime, size] and all(
                    Path(k).exists() and Path(k).stat().st_mtime == v for k, v in old["lists"].items()):
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        try:
            book = goodnotes.read(f)
            papers, lists = [], {}
            for k, data in enumerate(book.originals().values(), 1):
                with fitz.open(stream=data, filetype="pdf") as doc:
                    if not any(page.get_text().strip() or page.get_image_info() for page in doc):
                        continue                           # ruled paper
                pdf = folder / f"original-{k}.pdf"
                if not pdf.exists() or pdf.read_bytes() != data:
                    pdf.with_suffix(".npz").unlink(missing_ok=True)
                    put(pdf, data)
                papers.append({**describe(pdf), "id": hashlib.sha1(data).hexdigest()[:16]})
                lists[str(outline.kept_at(pdf))] = outline.kept_at(pdf).stat().st_mtime
            put(folder / "index.json", {"made": MADE, "name": f.stem, "from": str(f), "stamp": [mtime, size], "lists": lists, "papers": papers})
            done += 1
        except Exception as e:  # noqa: BLE001 - one notebook that cannot be read must not cost the others
            print(f"{f.name}: {type(e).__name__}: {e}", flush=True)
    return done


class Refresher:
    """Runs refresh() in a low-priority process now and then. Never waits for it."""

    def __init__(self, log=None):
        self.log, self.process, self.next = log, None, 0.0

    def poll(self) -> bool:
        """True when a run has just ended: there may be new pages."""
        ended = self.process is not None and self.process.poll() is not None
        if ended:
            self.process = None
        if self.process is None and time.monotonic() >= self.next:
            self.next = time.monotonic() + EVERY
            flags = 0x00004000 | 0x08000000 if os.name == "nt" else 0       # below normal priority, no window
            env = {**os.environ, "PYTHONIOENCODING": "utf-8", "OMP_NUM_THREADS": "2"}
            try:
                self.process = subprocess.Popen([sys.executable, str(ROOT / "pages.py")], creationflags=flags, env=env,
                                                stdin=subprocess.DEVNULL, stdout=self.log or subprocess.DEVNULL,
                                                stderr=self.log or subprocess.DEVNULL)
            except OSError as e:                           # study goes on with the pages there are
                print(f"backups are not read: {e}", flush=True)
        return ended

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()


# ---------------------------------------------------------------- finding the page on the screen
class Paper:
    """One original PDF."""

    def __init__(self, folder: Path, name: str, data: dict, source: str = ""):
        self.path, self.name, self.source = folder / data["file"], name, source     # SOURCE: the backup it comes from
        self.id, self.problems, self.loose = data["id"], data["problems"], set(data["loose"])
        self.words = [set(w) for w in data["words"]]
        self._doc = self._locator = None

    @property
    def doc(self):
        if self._doc is None:
            import pymupdf as fitz
            self._doc = fitz.open(self.path)
        return self._doc

    @property
    def locator(self):
        if self._locator is None:
            from capture import Locator
            saved = self.path.with_suffix(".npz")
            self._locator = Locator(self.doc, saved=saved if saved.exists() else None)
        return self._locator

    def close(self):
        if self._doc is not None:
            self._doc.close()
        if self._locator is not None and self._locator.saved:
            self._locator.saved.close()
        self._doc = self._locator = None

    def under(self, page: int, top: float, bottom: float) -> dict:
        """What a mark from TOP to BOTTOM (points) on PAGE is on: {"problems": [one, or two when it lies across
        the line between them, or none on a page that is no problem's], "part": name of the part or None, "sure":
        False below a heading nobody could name, inside what is taken for the problem}."""
        at, tall = (top + bottom) / 2, bottom - top
        if page in self.loose:
            return {"problems": [], "part": None, "sure": True}
        starts = [(tuple(p["start"]), k) for k, p in enumerate(self.problems)]
        before = [k for s, k in starts if s <= (page, at)]
        for (n, y), k in starts:
            if n == page and k and top + .1 * tall < y < bottom - .1 * tall:
                return {"problems": [self.problems[k - 1], self.problems[k]], "part": None, "sure": True}
        if not before:
            return {"problems": [], "part": None, "sure": True}
        p = self.problems[before[-1]]
        part = [name for name, start in p["parts"] if tuple(start) <= (page, at)]
        return {"problems": [p], "part": part[-1] if part else None,
                "sure": not p["mixed"] or (page, at) < tuple(p["mixed"])}


@dataclass
class Place:
    """A view of the screen on a page: points = pixels * scale + (left, top)."""
    paper: Paper
    page: int
    scale: float
    left: float
    top: float
    how: str = "picture"


def fits(view, target, scale, dx, dy) -> bool:
    """Is what is printed on TARGET really there on VIEW, wherever they overlap? Another paper made from the same
    template has the same head and lines at the same heights: that gets to about 76%; the right page to 87% and more."""
    import cv2 as cv
    import numpy as np
    from PIL import Image

    w, h, dx, dy = round(view.width * scale), round(view.height * scale), round(dx), round(dy)
    left, top, right, bottom = max(dx, 0), max(dy, 0), min(dx + w, target.width), min(dy + h, target.height)
    if min(right - left, bottom - top) < 50:
        return False
    small = view.convert("L").resize((w, h), Image.Resampling.LANCZOS)
    seen = np.asarray(small.crop((left - dx, top - dy, right - dx, bottom - dy))) < 155
    print_ = np.asarray(target.crop((left, top, right, bottom)).convert("L")) < 155
    found = print_ & (cv.dilate(seen.astype("uint8"), np.ones((3, 3), np.uint8)) > 0)
    return print_.sum() >= 60 and found.sum() >= .82 * print_.sum()


class View:
    """A piece of the screen, and its corners when it is drawn as large as the pages are (1.5 pixels per point)."""

    def __init__(self, image):
        self.image, self.known = image, {}

    def at(self, zoom: float):
        from capture import sift_points
        from PIL import Image

        width = min(self.image.width, max(300, round(self.image.width * zoom * 1.5)))
        for w, points in self.known.items():
            if abs(w - width) < .03 * width:
                return points
        ratio = self.image.width / width
        xy, rows = sift_points(self.image.resize((width, round(self.image.height / ratio)), Image.Resampling.LANCZOS))
        self.known[width] = xy * ratio if len(xy) else xy, rows
        return self.known[width]


class Library:
    """Every page kept on the disk, looked up by its text first and its picture second."""

    def __init__(self, root: Path = HOME):
        self.root, self.papers, self.stamps, self.last = Path(root), {}, {}, None
        self.looks = OrderedDict()                         # the last pages drawn
        self.reload()

    def reload(self) -> None:
        for f in self.root.glob("*/index.json"):
            try:
                stamp = f.stat().st_mtime_ns
                if self.stamps.get(f) == stamp:
                    continue
                data = json.loads(f.read_text(encoding="utf-8"))
                new = [Paper(f.parent, data["name"], p, data.get("from", "")) for p in data["papers"]]
            except (OSError, ValueError, KeyError, TypeError):
                continue                                   # damaged or being written: the next refresh repairs it
            for p in self.papers.get(f, []):
                p.close()
                self.looks = OrderedDict((k, v) for k, v in self.looks.items() if k[0] is not p)
            if self.last and self.last.paper in self.papers.get(f, []):
                self.last = None
            self.papers[f], self.stamps[f] = new, stamp

    def all(self) -> list[Paper]:
        return [p for ps in self.papers.values() for p in ps]

    def close(self):
        for p in self.all():
            p.close()

    def named(self, tabs: list[str]) -> list[Paper]:
        """The notebooks whose names stand in the tab bar (Goodnotes shortens long ones)."""
        plain = lambda s: re.sub(r"[\W_]+", "", s.casefold())
        whole = {*map(plain, tabs)} - {""}                # "hw3" is too short to be the beginning of a name
        seen = [t for t in whole if len(t) >= 4]
        hit = lambda name: name in whole or any(name.startswith(t) or t.startswith(name) for t in seen if len(name) >= 4)
        return [p for p in self.all() if hit(plain(p.name))]

    def rank(self, text: set[str], papers: list[Paper]) -> list[tuple]:
        """[(score, paper, page)], the most telling common words first."""
        rows = [(p, n, w) for p in papers for n, w in enumerate(p.words, 1) if w]
        count = Counter(x for *_, w in rows for x in w)
        weight = {x: math.log(1 + len(rows) / c) for x, c in count.items()}
        scored = [(sum(weight[x] for x in text & w), k) for k, (_, _, w) in enumerate(rows)]
        return [(s, *rows[k][:2]) for s, k in sorted(scored, key=lambda t: (-t[0], t[1])) if s > 0]

    def look(self, paper: Paper, page: int):
        """The page drawn as large as Locator does (1.5 pixels per point)."""
        key = paper, page
        if key not in self.looks:
            self.looks[key] = render(paper.doc[page - 1], 1.5)
            while len(self.looks) > 12:
                self.looks.popitem(last=False)
        self.looks.move_to_end(key)
        return self.looks[key]

    def pictures(self, view, among: dict, zooms) -> list[tuple]:
        """[(matching points, Place)] for the pages in AMONG {paper: [page, ...]} that really show what VIEW shows.
        ZOOMS: guesses of how many points of the page one pixel is, the likeliest first; the first that finds a page
        ends the search. The guess matters: a page of dense print has far more corners than are kept, and both
        sides keep the same ones only when they are drawn at the same size."""
        for points in map(view.at, zooms):
            out = []
            for paper, pages in among.items():
                for count, page, m in paper.locator.fits(points, paper.locator.shortlist(points, list(pages))):
                    if fits(view.image, self.look(paper, page), m[0, 0] * 1.5, m[0, 2] * 1.5, m[1, 2] * 1.5):
                        out.append((count, Place(paper, page, float(m[0, 0]), float(m[0, 2]), float(m[1, 2]))))
            if out:
                return sorted(out, key=lambda t: -t[0])
        return []

    def find(self, view, read, tabs=()) -> Place | None:
        """The page VIEW shows, or None when that is not certain. TABS: the names in the tab bar. READ() gives the text
        lines of VIEW [(middle y, text)]; it can take seconds and is only asked for when the pictures do not decide."""
        view = View(view)
        zooms = [612 / view.image.width * part for part in (1, .74, .55)]       # the page's whole width, or part of it
        if self.last and self.last.paper.path.exists():    # the same page as before, or the one next to it
            zooms.insert(0, self.last.scale)
            near = [n for n in (self.last.page, self.last.page + 1, self.last.page - 1)
                    if 1 <= n <= len(self.last.paper.words)]
            if self._clear(self.pictures(view, {self.last.paper: near}, zooms[:2])):
                return self.last
        named = self.named(tabs)
        if 0 < sum(len(p.words) for p in named) <= 80:     # known by name: look at every page, a second at most
            if self._clear(self.pictures(view, {p: range(1, len(p.words) + 1) for p in named}, zooms)):
                return self.last
        lines = read()
        text = words(" ".join(t for _, t in lines))
        if len(text) < 4:
            return None
        for pool in ([named] if named else []) + [self.all()]:
            place = self._among(view, zooms, lines, text, pool, named)
            if place:
                self.last = place
                return place
        return None                                        # nothing printed in sight could be any page: no guess

    def _clear(self, hits) -> bool:
        """One page stands out: that is where we are."""
        if hits and hits[0][0] >= 40 and (len(hits) == 1 or hits[0][0] > 1.6 * hits[1][0]):
            self.last = hits[0][1]
            return True
        return False

    def _among(self, view, zooms, lines, text, pool, named):
        ranked = self.rank(text, pool)
        if not ranked or ranked[0][0] < 6:
            return None
        # the same PDF imported twice is one page; so are two versions with the same words
        same = lambda a, b: a.paper.id == b.paper.id and a.page == b.page
        among = {}
        for _, paper, page in ranked[:6]:
            among.setdefault(paper, []).append(page)
        hits = self.pictures(view, among, zooms)
        if hits:
            rivals = [h for h in hits[1:] if not same(h[1], hits[0][1])]
            if not rivals or hits[0][0] > 1.35 * rivals[0][0]:
                return hits[0][1]
            twin = alike(hits[0][1].paper.words[hits[0][1].page - 1], rivals[0][1].paper.words[rivals[0][1].page - 1])
            if twin > .9 and (hits[0][1].paper in named) != (rivals[0][1].paper in named):
                return next(p for _, p in (hits[0], rivals[0]) if p.paper in named)
            return None
        best = ranked[0]
        best_words = best[1].words[best[2] - 1]
        other = next((s for s, p, n in ranked[1:] if alike(p.words[n - 1], best_words) < .8), 0)
        if best[0] > 8 and best[0] > 1.5 * other and len(text & best_words) >= .5 * len(text):
            return self.by_text(best[1], best[2], lines)
        return None

    def by_text(self, paper, page, lines) -> Place | None:
        """Handwriting can hide the picture; the printed lines still say how high on the page the view is."""
        import numpy as np

        here = [((x.top + x.bottom) / 2, words(x.text)) for x in outline.page_lines(paper.doc[page - 1])]
        pairs = []
        for y, t in lines:
            w = words(t)
            near = sorted(((alike(w, v), py) for py, v in here), reverse=True)[:2]
            if len(w) >= 3 and near and near[0][0] >= .5 and (len(near) == 1 or near[0][0] > near[1][0] + .15):
                pairs.append((y, near[0][1]))
        if len(pairs) < 2:
            return None
        slopes = [(b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(pairs) for b in pairs[i + 1:] if b[0] - a[0] > 20]
        if not slopes or not .1 < (scale := float(np.median(slopes))) < 2:
            return None
        offsets = [py - y * scale for y, py in pairs]
        top = float(np.median(offsets))
        good = sum(abs(o - top) < 12 for o in offsets)
        return Place(paper, page, scale, 0.0, top, "text") if good >= 2 and good >= .6 * len(pairs) else None


# ---------------------------------------------------------------- pages stitched from the screen
@dataclass
class Kept:
    path: Path                          # the .webp; its .json lies beside it
    words: set
    lines: list
    page: tuple | None
    size: tuple
    at: float = 0.0


class Seen:
    """Stitched pages on the disk. Every method may be slow: call it from a background thread."""

    def __init__(self, root: Path = HOME, log=print):
        self.root, self.log, self.kept, self.failed = Path(root), log, [], False
        for f in self.root.glob("*/seen/*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                k = Kept(f.with_suffix(".webp"), set(d["words"]), [tuple(x) for x in d["lines"]],
                         tuple(d["page"]) if d["page"] else None, tuple(d["size"]), d["at"])
                if k.path.exists():
                    self.kept.append(k)
            except (OSError, ValueError, KeyError, TypeError):
                pass                                       # a damaged file is one page less, nothing more

    def match(self, image, text: set[str]):
        """(kept page, its picture, how it lies on IMAGE) for the kept page that shows the same page as IMAGE."""
        from PIL import Image

        from notebook import alignment, features, same_content

        ranked = sorted(self.kept, key=lambda k: -len(k.words & text) / max(1, min(len(k.words), len(text))))[:3]
        points = None
        for k in ranked:
            if len(k.words & text) < 5 or len(k.words & text) < .4 * min(len(k.words), len(text)):
                break
            try:
                with Image.open(k.path) as f:
                    old = f.convert("RGB")
            except OSError:
                self.kept.remove(k)
                continue
            points = points or features(image)
            fit = alignment(features(old), points)
            if fit and fit[0] >= 22 and same_content(old, image, *fit[1:]):
                return k, old, fit[1:]
        return None

    def save(self, notebook: str, image, layout) -> Kept | None:
        """Keep a page; one kept earlier that shows the same page is replaced."""
        text = words(" ".join(x[-1] for x in layout.lines))
        if len(text) < 5:
            return None
        same = self.match(image, text)
        path = same[0].path if same else self.root / folder_name(notebook or "未命名") / "seen" / f"{time.time_ns():x}.webp"
        k = Kept(path, text, [tuple(x) for x in layout.lines], layout.page, image.size, time.time())
        try:
            data = io.BytesIO()
            image.save(data, "WEBP", quality=80, method=2)
            put(path, data.getvalue())
            put(path.with_suffix(".json"), {"words": sorted(text), "lines": k.lines, "page": k.page, "size": k.size, "at": k.at})
        except OSError as e:
            if not self.failed:
                self.log("pages_not_kept", msg=str(e)[:200])
                self.failed = True
            return None
        self.kept = [x for x in self.kept if x.path != path] + [k]
        return k


if __name__ == "__main__":
    print("notebooks read:", refresh())
