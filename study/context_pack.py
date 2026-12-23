"""Build a question from the session. Recognition runs locally on demand."""

import re
from dataclasses import dataclass
from functools import lru_cache
from difflib import SequenceMatcher

import cv2 as cv
import numpy as np
from PIL import Image

import outline
from margin import reader
from capture import screen
from paper import render, stack


@dataclass
class Layout:
    lines: list
    page: tuple | None = None
    ocr: bool = False

    @property
    def titles(self):
        return [(y, h, major, part) for y, h, major, part, _ in self.lines if major or part]


WORDED = re.compile(r"\W*(problem|question|exercise|task|checkpoint)\b", re.I)


def heading(text):
    """(problem, part) a line starts with, "" where there is none; ("appendix", "") over a reference page.
    What a label is comes from outline.label; here only one line is seen, so the doubtful ones are left out."""
    if re.match(r"\W*(reference|appendix)\b", text, re.I):
        return "appendix", ""
    lab = outline.label(text)
    if not lab:
        return "", ""
    if lab.kind == "n.n":
        a, dot, b = lab.id.partition(".")
        return (a, "." + b) if dot else (lab.id, "")
    if lab.kind == "n":
        if lab.word == "part":
            return "", "." + lab.id
        worded = lab.word or lab.points is not None
        if int(lab.id) > 60 or not (worded or lab.close or re.search(r"\(\d+\s*points?\)", text, re.I)):
            return "", ""
        return lab.id, lab.inner.id.lower() if lab.inner and len(lab.inner.id) == 1 else ""
    if len(lab.id) == 1 and lab.close and lab.id.lower() not in "ivx":
        return "", lab.id.lower()
    return "", ""


def in_sequence(lines):
    """A number that does not fit between its neighbours is handwriting ("231 = ...", "3." for ">= 0"): of the bare
    numbers on a page keep the longest run that counts up by one; the ones with a word before them stay."""
    said = lambda i: len(re.findall(r"[A-Za-z]{3,}", lines[i][4])) >= 3                   # a sentence follows
    bare = [i for i, (_, _, n, p, t) in enumerate(lines) if n.isdigit() and not WORDED.match(t)]
    lines = [(y, h, "", "", t) if i in bare and p.startswith(".") and not re.search(r"[A-Za-z]{3}", t) else (y, h, n, p, t)
             for i, (y, h, n, p, t) in enumerate(lines)]                                  # "9.3" out of a computation
    bare = [i for i in bare if lines[i][2] and not lines[i][3]]
    fixed = {int(lines[i][2]) for i in range(len(lines)) if lines[i][2].isdigit() and WORDED.match(lines[i][4])}
    best = []
    for k, i in enumerate(bare):
        run = [i]
        for j in bare[k + 1:]:
            if int(lines[j][2]) == int(lines[run[-1]][2]) + 1:
                run.append(j)
        if (len(run), said(i)) > (len(best), bool(best) and said(best[0])):
            best = run
    if len(best) == 1:                                     # alone: a printed sentence, or next to a sure one
        near = {int(lines[best[0]][2]) - 1, int(lines[best[0]][2]) + 1} & fixed
        if not near and (fixed or not said(best[0]) and not re.fullmatch(r"\W*\d+\s*[.)]\W*", lines[best[0]][4])):
            best = []
    heads = [i for i, row in enumerate(lines) if row[2] or row[3]]
    for prev, i, nxt in zip(heads, heads[1:], heads[2:]):  # "(a) ... 3. ... (b)": the 3 stands inside a problem
        before, after = lines[prev][3], lines[nxt][3]
        if i in best and len(before) == len(after) == 1 and ord(after) == ord(before) + 1 and not lines[nxt][2]:
            best.remove(i)
    return [(y, h, "" if i in bare and i not in best else n, p, t) for i, (y, h, n, p, t) in enumerate(lines)]


def scan(sheet):
    if sheet.layout is not None:
        return sheet.layout
    lines = []
    page = None
    im = sheet.image
    # Overlapping recognition windows avoid shrinking tall pages to illegible text.
    for start in range(0, im.height, 1536):
        # Keep colored print: some PDFs use blue links for reference page numbers.
        mono = np.asarray(im.crop((0, start, im.width, min(start + 1664, im.height))).convert("L"))
        result = reader()(cv.cvtColor(mono, cv.COLOR_GRAY2BGR), use_cls=False)
        if result.boxes is None:
            continue
        for rect, text, score in zip(result.boxes, result.txts, result.scores):
            if score < 0.62:
                continue
            x, y, _w, h = cv.boundingRect(rect.astype("float32"))
            if (start and y + h / 2 < 64) or (start + 1664 < im.height and y + h / 2 >= 1600):
                continue
            m = re.search(r"\bpage\s*(\d+)\s*(?:of|/)\s*(\d+)", text, re.IGNORECASE)
            if m:
                page = (int(m[1]), int(m[2]))
            major, part = heading(text) if x < im.width * 0.39 else ("", "")
            if major.isdigit() and not part and not WORDED.match(text):
                # Don't turn isolated handwritten numbers or colored formulas into headings.
                rgb = np.asarray(im.crop((x, start + y, x + _w, start + y + h)))
                if (rgb.max(axis=2) < 140).sum() < max(10, h // 2):
                    major = ""
            lines.append((start + y, h, major, part, text))
    lines.sort()
    sheet.layout = Layout(in_sequence(lines), page, ocr=True)
    return sheet.layout


def images(clips):
    """Pack whole sections, splitting only unusually tall sheets at low-ink rows."""
    chunks = []
    for pic in clips:
        while pic.height > 3300:
            area = np.asarray(pic.crop((0, 2850, pic.width, 3250)).convert("L"))
            end = 2850 + int(np.argmin((area < 185).sum(axis=1)))
            chunks.append(pic.crop((0, 0, pic.width, end)))
            pic = pic.crop((0, end, pic.width, pic.height))
        chunks.append(pic)
    groups = []
    group = []
    for pic in chunks:
        if group and sum(p.height + 10 for p in group) + pic.height > 3380:
            groups.append(stack(group))
            group = []
        group.append(pic)
    if group:
        groups.append(stack(group))
    return groups


UNNUMBERED = "没认出题号，附上这一段。"


def prompt(label, notes, whole=False):
    head = re.fullmatch(r"(.*\D) (\d\S*)", label)       # "Part II 3(b)", "Recitation 13 1"
    text = UNNUMBERED if not label else f"{head[1]} 第 {head[2]} 题。" if head else f"第 {label} 题。"
    if notes:
        text += "材料提示：" + "；".join(dict.fromkeys(notes)) + "。"
        if not whole:
            text += "缺条件请指出，不要猜测。"
    return text


def ordered_pages(book, current):
    """Join separate sheets only with a unique printed-page sequence."""
    page = scan(current).page
    if not page:
        return [current]
    numbered = {}
    for s in book.sheets:
        key = scan(s).page
        if key and key[1] == page[1]:
            numbered.setdefault(key[0], []).append(s)
    if len(numbered[page[0]]) != 1:
        return [current]
    first = last = page[0]
    while len(numbered.get(first - 1, ())) == 1:
        first -= 1
    while len(numbered.get(last + 1, ())) == 1:
        last += 1
    return [numbered[i][0] for i in range(first, last + 1)]


def common_heading(before, after, letter):
    """Compare the printed text following a repeated label, not the letter alone."""

    def heading(sheet):
        for y, _, _, part, text in scan(sheet).lines:
            if part == letter:
                return y, re.sub(r"[^a-z0-9]", "", text.lower())
        return 0, ""

    cut, a = heading(before)
    _, b = heading(after)
    size = min(len(a), len(b), 64)
    return cut if size >= 16 and SequenceMatcher(None, a[:size], b[:size]).ratio() > 0.72 else 0


def overlap_prefix(book, pages, current, cy):
    from notebook import Sheet

    rows = scan(current).titles
    prior = [r for r in rows if r[0] <= cy]
    if len(pages) != 1 or not prior or any(r[2] for r in prior):
        return None
    first = prior[0][3]
    if len(first) != 1:
        return None
    candidates = []
    for s in book.sheets:
        if s is current:
            continue
        previous = scan(s)
        if previous.page and scan(current).page and previous.page != scan(current).page:
            continue
        cut = common_heading(s, current, first)
        if not cut:
            continue
        before = [r for r in previous.titles if r[0] < cut]
        if not before:
            continue
        roots = [r[2] for r in before if r[2]]
        parts = [r[3] for r in before if r[3]]
        if not parts and not roots:
            continue
        if parts and (len(parts[-1]) != 1 or ord(parts[-1]) + 1 != ord(first)):
            continue
        candidates.append((s, cut, roots[-1] if roots else "", len(parts)))
    if not candidates or len({r for _, _, r, _ in candidates if r}) > 1:
        return None
    source, cut, _, _ = max(candidates, key=lambda item: (bool(item[2]), item[3], item[0].serial))

    # Split at the repeated heading: preserve the earlier answer above, the
    # latest writing below. Coordinates of the physical cache remain unchanged.
    def fragment(s, top, bottom):
        lines = [(y - top, h, n, p, t) for y, h, n, p, t in scan(s).lines if top <= y < bottom]
        return Sheet(s.image.crop((0, top, s.image.width, bottom)), (), s.serial, Layout(lines))

    top = prior[0][0]
    tail = fragment(current, top, current.image.height)
    return [fragment(source, 0, cut), tail], tail, cy - top


def find_prefix(book, pages, current, cy):
    """Recover earlier parts after a swipe with no shared pixels or page number.

    Only accept a unique chain of consecutive printed letters. Guessed joins
    remain local. A different major heading ends the search immediately.
    """
    chain = list(pages)
    while True:
        seen = []
        for s in chain:
            seen.extend(row for row in scan(s).titles if s is not current or row[0] <= cy)
            if s is current:
                break
        if any(n for _, _, n, _ in seen) or not seen:
            break
        _, height, _, first = seen[0]
        if len(first) != 1 or first <= "a":
            break
        candidates = []
        for s in book.sheets:
            if s in chain:
                continue
            prev = scan(s)
            following = scan(chain[0])
            if (
                prev.page
                and following.page
                and (prev.page[1] != following.page[1] or prev.page[0] + 1 != following.page[0])
            ):
                continue
            if not prev.titles:
                continue
            _, last_h, n, last = prev.titles[-1]
            if n or len(last) != 1 or ord(last) + 1 != ord(first):
                continue
            if not 0.55 < last_h / height < 1.8:
                continue
            candidates.append(s)
        if len(candidates) != 1:
            break
        chain.insert(0, candidates[0])
    return chain


def section(pages, current, cy):
    offsets = {}
    marks = []
    offset = 0
    for sheet in pages:
        offsets[sheet] = offset
        marks.extend((offset + y, h, n, p) for y, h, n, p in scan(sheet).titles)
        offset += sheet.image.height
    at = offsets[current] + cy
    prior = [m for m in marks if m[0] <= at and m[2]]
    unidentified = not prior
    if unidentified:
        # A zoomed view can cut off the number at the left edge. Preserve
        # available question context for local inspection instead of a tiny crop.
        if not any(y <= at and p for y, _, _, p in marks):
            raise ValueError("尚未看到大题或小问编号，请在题目旁重圈")
        prior = [(0, 0, "（编号未识别）", "")]
    number = prior[-1][2]
    if number == "appendix":
        raise ValueError("标记落在附页")
    start = prior[-1][0]
    for y, _, major, _ in reversed(prior):
        if major != number:
            break
        start = y
    end = next((y for y, _, major, _ in marks if y > at and major and major != number), offset)
    inside = [m for m in marks if start <= m[0] < end]
    if start and abs(start - at) < prior[-1][1] * 0.15:    # on the line between two problems: both
        above = [m for m in marks if m[0] < start and m[2] and m[2] != number]
        if above:
            first = next(m[0] for m in marks if m[2] == above[-1][2])
            clips = [s.image.crop((0, max(0, first - off), s.image.width, min(s.image.height, end - off)))
                     for s, off in offsets.items() if min(s.image.height, end - off) > max(0, first - off)]
            return f"{above[-1][2]}、{number}", clips, set(), ["圈在这两题的交界处"]
    part = [p for y, _, _, p in inside if y <= at and p]
    suffix = part[-1] if part else ""
    label = "" if unidentified else number + (suffix if suffix.startswith(".") else f"({suffix})" if suffix else "")
    notes = []
    if unidentified:
        notes.append("可能不是整道题")
    if prior[0][0] == start and prior[0][3].startswith("."):
        start = 0
        notes.append("只找到小问编号，共用题干可能不全")
    if end == offset:
        notes.append("只含已看过的范围，大题末尾未确认")
    parts = [p for _, _, _, p in inside if p]
    if parts:
        indices = [int(p[1:]) if p.startswith(".") else ord(p) - 96 for p in parts]
        if indices != list(range(1, len(indices) + 1)):
            notes.append("小问编号不连续，前后可能有遗漏")
        if not suffix:
            notes.append("标记靠近共用题干，请确认关注的小问")
    clips = []
    refs = set()
    page_refs = set()
    for s, off in offsets.items():
        top = max(0, start - off)
        bottom = min(s.image.height, end - off)
        if bottom <= top:
            continue
        # Suppress a following
        # page containing only its printed header before the next problem.
        if clips and not top and bottom < s.image.height and scan(s).page:
            before = [text for y, _, _, _, text in scan(s).lines if y < bottom]
            if before and all(re.match(r"page\s*\d+", text, re.IGNORECASE) for text in before):
                continue
        # Include superscripts and tall strokes above the OCR line box.
        margin = next((h for y, h, _, _ in marks if y == start), 0) if scan(s).ocr else 0
        clips.append(s.image.crop((0, max(0, top - margin), s.image.width, bottom)))
        for y, _, _, _, text in scan(s).lines:
            if top <= y < bottom:
                refs.update(re.findall(r"(?:problem|question)\s*(\d{1,3})\b", text, re.IGNORECASE))
                page_refs.update(
                    int(p)
                    for p in re.findall(r"\bpage\s+(\d+)\b(?!\s*(?:/|of\b))", text, re.IGNORECASE)
                )
    for n in sorted(page_refs):
        matches = [p for p in pages if scan(p).page and scan(p).page[0] == n]
        # Nonconsecutive pages are retrieved in worksheet_pack from the same session.
        if not matches or not (start <= offsets[matches[0]] < end):
            refs.add(f"page:{n}")
    return label, clips, refs - {number}, notes


def worksheet_pack(book, current, cy):
    numbered = ordered_pages(book, current)
    shared = overlap_prefix(book, numbered, current, cy)
    if shared:
        numbered, current, cy = shared                     # joined where the same heading stands on both
    pages = find_prefix(book, numbered, current, cy)
    label, clips, refs, notes = section(pages, current, cy)
    if len(pages) > len(numbered):
        label = ""                                         # what lies between the two was not seen: no number
        notes.append("按连续小问补入前屏，请核对衔接处")
    for ref in sorted(refs):
        if ref.startswith("page:"):
            num = int(ref.split(":")[1])
            header = scan(current).page
            matches = [
                s
                for s in book.sheets
                if scan(s).page
                and scan(s).page[0] == num
                and (not header or scan(s).page[1] == header[1])
            ]
            if len(matches) == 1:
                clips.append(matches[0].image)
                notes.append(f"另附已看过的印刷第 {num} 页")
            else:
                notes.append(f"引用的印刷第 {num} 页未看到或不唯一")
            continue
        matches = [
            (s, y, h) for s in book.sheets for y, h, n, p in scan(s).titles if n == ref and not p
        ]
        if len(matches) != 1:
            notes.append(f"引用的 Problem {ref} 未看到或不唯一")
            continue
        s, y, h = matches[0]
        _, more, _, warnings = section(ordered_pages(book, s), s, y + h * 0.6)
        clips.extend(more)
        notes.append(f"另附已看过的 Problem {ref}")
        if warnings:
            notes.append("引用内容边界待核对")
    if book.evicted:
        notes.append("会话已释放最早的部分缓存")
    return prompt(label, notes), images(clips), any("另附" not in n for n in notes)


PAGE_ONLY = "圈在的这一页不属于哪道题，附上整页。"


def pdf_pack(place, frame, box, bounds):
    """The whole problem cut from the original PDF, and the screen as it is now. PLACE: where the view lies on the
    PDF (pages.py). At most four pictures: the stem and the circled part before pages the problem refers to."""
    top, bottom = ((y - bounds[1]) * place.scale + place.top for y in (box[1], box[3]))
    paper, now = place.paper, screen(frame, box, bounds)
    on = paper.under(place.page, top, bottom)
    pieces = [(*piece,) for p in on["problems"] for piece in p["cuts"]] if on["sure"] else []
    if not pieces:                                         # a formula sheet, a cover: this page, without a number
        return PAGE_ONLY if on["sure"] else UNNUMBERED, [render(paper.doc[place.page - 1], 2), now], ""
    at = max((i for i, (n, a, _) in enumerate(pieces) if (n, a) <= (place.page, bottom)), default=0)
    groups, tall = [], 0                                   # as few pictures as it takes, each at most 3300 high
    for i, (_, a, b) in enumerate(pieces):
        if not groups or tall + 2 * (b - a) > 3300:
            groups.append([])
            tall = 0
        groups[-1].append(i)
        tall += 2 * (b - a)
    whole = len(groups) <= 3
    if not whole:
        spot = next(k for k, g in enumerate(groups) if at in g)
        groups = [groups[k] for k in sorted({0, spot, min(spot + 1, len(groups) - 1)})]
    refs = list(dict.fromkeys(n for p in on["problems"] for n in p["refs"]))[:3 - len(groups)]
    pics = [cut(paper.path, tuple(pieces[i] for i in g)) for g in groups]
    pics = [p if p.convert("L").getextrema()[0] < 200 else render(paper.doc[pieces[g[0]][0] - 1], 2)      # never a white one
            for p, g in zip(pics, groups)]
    pics += [render(paper.doc[n - 1], 2) for n in refs]
    notes = []
    if len(on["problems"]) > 1:
        notes.append("圈在这两题的交界处")
    if refs:
        notes.append("另附题目提到的第 " + "、".join(map(str, refs)) + " 页")
    if not whole:
        notes.append("这题很长，只附了题干和圈到的部分")
    return prompt(on["part"] or "、".join(p["name"] for p in on["problems"]), notes, True), [*pics, now], ""


@lru_cache(24)
def cut(path, pieces):
    """Pieces (page, top, bottom) of a PDF, one under the other, clean at the edges (the study kit's cropping)."""
    import io

    import pymupdf as fitz
    import studypdf

    data = io.BytesIO()
    studypdf.crop_to_pdf(path, [{"page": page, "y": [top, bottom]} for page, top, bottom in pieces], data)
    with fitz.open(stream=data.getvalue(), filetype="pdf") as doc:
        return render(doc[0], 2)


def assemble(book, frame, box):
    current, cy = book.observe(frame, box)
    cy = book.reconnect(current, cy)
    return worksheet_pack(book, current, cy)
