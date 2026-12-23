"""Get everything ready while the pen is moving, so that a circle only has to pick it up (at most 3 s for what is
still being read). For each view, in this order: the page of the original PDF it shows (pages.py); the problem
stitched from the screen; the page as far as it was seen.

Threads: the session's own thread stitches and answers circles; `worker` does the text recognition; `finder` is the
only one that touches PDFs; `disk` keeps the stitched pages."""

import copy
import re
import time
import traceback
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from dataclasses import replace

import cv2 as cv
import numpy as np

from PIL import Image

from capture import screen
from context_pack import UNNUMBERED, cut, images, pdf_pack, scan, worksheet_pack
from margin import reader
from notebook import Notebook, Sheet, clean_panel
from pages import Place, words

WAIT = 3                                # seconds a circle waits for recognition that is still running
SETTLED = 5                             # seconds without a change before a page is written to the disk
ASK = "我卡在蓝框这里了。"


def similar(before, after):
    if before is after and before is not None:
        return True
    if before is None or before.size != after.size:
        return False
    a, b = [np.asarray(p.convert("L")) for p in (before, after)]
    delta = cv.absdiff(a, b)
    changed = cv.threshold(delta, 45, 255, cv.THRESH_BINARY)[1]
    # Keep tiny localized edits, even if only a minus sign was erased.
    return cv.countNonZero(changed) < max(40, a.size * 0.00012) and not cv.countNonZero(
        cv.morphologyEx(changed, cv.MORPH_OPEN, np.ones((2, 5), np.uint8))
    )


def folded(strip, width=1000, over=320):
    """A long strip in rows under each other: in the whole of it a short name ("hw8") is too small to be seen."""
    starts = range(0, max(1, strip.width - over), width - over)
    out = Image.new("RGB", (width, (strip.height + 20) * len(starts)), strip.getpixel((2, 2)))
    for k, x in enumerate(starts):
        out.paste(strip.crop((x, 0, min(x + width, strip.width), strip.height)), (0, k * (strip.height + 20)))
    return out


class Prepared:
    def __init__(self, library=None, seen=None):
        self.book = Notebook()
        self.library, self.seen, self.name = library, seen, ""
        self.finder = ThreadPoolExecutor(1, thread_name_prefix="study-find") if library else None
        self.disk = ThreadPoolExecutor(1, thread_name_prefix="study-disk") if seen else None
        self.views = []                                    # on the screen: (bounds, sheet, future Place, dy, factor)
        self.pins = []                                     # searches whose result is still to be noted on their page
        self.turn = 0                                      # counts the views looked at
        self.known = False                                 # is the notebook on the screen one of the library's?
        self.recent = None                                 # the last view that was found: (Place, height on the page)
        self.strip = None, None                            # the tab bar last read, and the future of its text
        self.saved, self.quiet, self.recalls = {}, {}, {}
        self.book.on_evict = self.keep if seen else None
        self.worker = ThreadPoolExecutor(1, thread_name_prefix="study-layout")
        if library:
            self.worker.submit(reader)                     # the recognition model takes two seconds to load
        self.jobs = {}
        self.last = None
        self.failed = 0
        self.related = {}
        self.signature = ()
        self.focused = False
        self.circled = None                                # what the last circle was on: (Paper, Paper.under()), or None
        self.single = set()
        self.prefix = {}

    def collect(self, *, refresh=True):
        for sheet, (snap, future) in list(self.jobs.items()):
            if sheet not in self.book.sheets:
                if future.cancel():
                    snap.image = None  # Cancelled work may still be in the executor queue.
                del self.jobs[sheet]
            elif future.done():
                del self.jobs[sheet]
                # Coalesce edits while OCR is busy. A delayed scan may have the
                # same dimensions but predate the latest strokes or erasure.
                if sheet.serial != snap.serial or sheet.image.size != snap.image.size:
                    if sheet.layout is None:
                        self.schedule(sheet)
                    continue
                try:
                    layout = future.result()
                except Exception:  # noqa: BLE001 - isolate failed OCR providers
                    self.failed += 1
                    continue
                sheet.layout = layout
                if self.seen and sheet not in self.recalls:     # was this page stitched on another day?
                    text = " ".join(row[-1] for row in layout.lines)
                    self.recalls[sheet] = snap.image.size, self.disk.submit(self.recall, snap.image, text)
                if refresh:
                    self.index()
        if self.seen:
            self.remember()

    # ---- the original PDF
    def locate(self, frame, bounds, dy, factor, rows, tabs, turn):
        """In `finder`: where this view lies on an original page (scale and offsets per pixel of FRAME), or None."""
        view = clean_panel(frame, bounds)[0]
        view = view.resize((max(1, round(view.width * factor)), max(1, round(view.height * factor))), Image.Resampling.LANCZOS)

        def read():
            layout = rows
            if hasattr(rows, "result"):
                while not rows.done():                     # seconds, for a page the pictures do not decide:
                    if turn != self.turn:                  # not while a newer view is waiting
                        raise CancelledError
                    time.sleep(.05)
                layout = rows.result()
            return [(y + h / 2 - dy, t) for y, h, _, _, t in layout.lines if dy <= y + h / 2 < dy + view.height]

        names = [t for *_, t in tabs.result().lines]
        self.known = bool(self.library.named(names))
        place = self.library.find(view, read, names)
        if place is None:
            self.name = self.name or max(names, key=len, default="")
            return None
        self.name = place.paper.name
        place = replace(place, scale=place.scale * factor)
        middle = (bounds[3] - bounds[1]) / 2 * place.scale + place.top
        self.recent = place, middle
        self.finder.submit(self.before)                    # drawn now, ready for the circle
        return place

    def read_tabs(self, frame):
        """The names in the tab bar, asked for before the page itself: they are short, and often enough."""
        top = min([bounds[1] for bounds, *_ in self.book.visible] + [round(frame.height * .12)])     # not the paper
        strip = frame.crop((0, round(frame.height * .015), frame.width, max(top, round(frame.height * .05))))
        if not similar(self.strip[0], strip):
            self.strip = strip, self.worker.submit(scan, Sheet(folded(strip), (), 0))

    def look(self, frame):
        for _, _, future, *_ in self.views:
            future.cancel()
        self.views = []
        self.turn += 1
        for bounds, sheet, dy, width in self.book.visible:
            rows = sheet.layout or (self.jobs[sheet][1] if sheet in self.jobs else None)
            if rows is not None:
                factor = width / (bounds[2] - bounds[0])
                self.views.append((bounds, sheet, self.finder.submit(
                    self.locate, frame, bounds, dy, factor, rows, self.strip[1], self.turn), dy, factor))
                self.pins.append((*self.views[-1][1:], sheet.added))

    def pin(self):
        """Note on each stitched page where it lies on the PDF. Further down the same page there may be only
        handwriting in sight: then the place comes from here."""
        late = []
        for pin in self.pins:
            sheet, future, dy, factor, added = pin
            if not future.done():
                late.append(pin)
            elif sheet in self.book.sheets and not future.cancelled() and not future.exception() and future.result():
                place = future.result()
                scale = place.scale / factor               # the picture may have grown on top meanwhile
                sheet.pdf = place.paper, place.page, scale, place.top - (dy + sheet.added - added) * scale
        self.pins = late

    def _original(self, frame, box):
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for bounds, sheet, future, dy, factor in self.views:
            if not (bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]):
                continue
            place = None
            self.pin()
            try:
                place = future.result(timeout=.5 if sheet.pdf else WAIT)
            except (CancelledError, TimeoutError):
                pass
            except Exception:  # noqa: BLE001 - the stitched page is still there
                traceback.print_exc()
            if not place and sheet.pdf:
                paper, page, scale, top = sheet.pdf
                place = Place(paper, page, scale * factor, 0.0, top + dy * scale, "stitched")
            if place:
                self.turn += not future.done()             # a search still waiting for text gives way
                try:
                    pack = self.finder.submit(pdf_pack, place, frame, box, bounds).result(timeout=2 * WAIT)
                    self.circled = place.paper, place.paper.under(
                        place.page, *((v - bounds[1]) * place.scale + place.top for v in (box[1], box[3])))
                    return pack
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        return None

    # ---- stitched pages on the disk
    def recall(self, image, text):
        return self.seen.match(image, words(text))

    def keep(self, sheet):
        if sheet.layout is not None and self.saved.get(sheet) != (sheet.serial, sheet.image.size):
            self.saved[sheet] = sheet.serial, sheet.image.size
            self.disk.submit(self.seen.save, self.name, sheet.image.copy(), sheet.layout)

    def remember(self):
        now = time.monotonic()
        self.pin()
        for sheet, (size, future) in list(self.recalls.items()):
            if sheet not in self.book.sheets:
                del self.recalls[sheet]
            elif future is not None and future.done():
                self.recalls[sheet] = size, None
                found = None if future.exception() else future.result()
                if found and sheet.image.size == size and self.book.absorb(sheet, found[1], found[2], found[0].lines):
                    self.index()
        visible = [s for _, s, *_ in self.book.visible]
        for sheet in self.book.sheets:
            if self.quiet.get(sheet, (None,))[0] != sheet.serial:
                self.quiet[sheet] = sheet.serial, now
            elif (now - self.quiet[sheet][1] >= SETTLED or sheet not in visible) and sheet in self.recalls \
                    and self.recalls[sheet][1] is None:
                self.keep(sheet)
        for known in (self.quiet, self.saved):
            for sheet in [s for s in known if s not in self.book.sheets]:
                del known[sheet]

    def schedule(self, sheet):
        snap = sheet.snapshot()
        self.jobs[sheet] = snap, self.worker.submit(scan, snap)

    def index(self):
        # Resolve candidate sets during observation, never run OCR from select.
        sheets = [s for s in self.book.sheets if s.layout is not None]
        key = tuple((s, id(s.layout)) for s in sheets)
        if key == self.signature:
            return
        self.signature = key
        self.related = {}
        self.single.clear()
        pages = {}
        majors = {}
        for s in sheets:
            if s.layout.page:
                pages.setdefault(s.layout.page[0], []).append(s)
            for _, _, n, _ in s.layout.titles:
                if n:
                    majors.setdefault(n, []).append(s)
        for s in sheets:
            group = dict.fromkeys(sheets[max(0, sheets.index(s) - 5) : sheets.index(s) + 1])
            if s.layout.page:
                n, total = s.layout.page
                for step in (-1, 1):
                    k = n + step
                    while len(pages.get(k, [])) == 1 and pages[k][0].layout.page[1] == total:
                        group[pages[k][0]] = None
                        k += step
            for item in list(group):
                for *_, text in item.layout.lines:
                    for kind, n in re.findall(r"(page|problem|question)\s*(\d+)\b", text.lower()):
                        group.update(
                            dict.fromkeys(
                                pages.get(int(n), []) if kind == "page" else majors.get(n, [])
                            )
                        )
            self.related[s] = list(group)
            # A self-contained numbered exercise surrounded by adjacent numbered
            # exercises on separate sheets. No guessed subparts or references.
            if len(s.layout.titles) == 1:
                top, _h, n, part = s.layout.titles[0]
                if (
                    n.isdigit()
                    and not part
                    and top < s.image.height * 0.3
                    and any(k in majors for k in (str(int(n) - 1), str(int(n) + 1)))
                    and any(y == top and len(txt) > 6 for y, _, _, _, txt in s.layout.lines)
                ):
                    self.single.add(s)

    def observe(self, frame):
        self.collect()
        if similar(self.last, frame):
            return
        self.pin()
        # Retain confirmed, closed sections above a newly appended strip.
        # An unfinished last section cannot use this shortcut.
        old = {s: (s.layout, s.image.size) for s in self.book.sheets if s.layout and s.viewport}
        self.book.observe(frame)
        for s in list(self.prefix):
            if s not in self.book.sheets or s.layout:
                self.prefix.pop(s)
        for s, (layout, (width, height)) in old.items():
            if (
                s in self.book.sheets
                and s.layout is None
                and s.viewport
                and s.image.width == width
                and s.image.height > height
                and s.viewport[1] + s.viewport[3] == s.image.height
            ):
                self.prefix[s] = layout
            elif s.layout is None:
                self.prefix.pop(s, None)
        self.last = frame
        self.collect()
        self.index()
        if self.library:
            self.read_tabs(frame)
        for sheet in self.book.sheets[-6:]:
            if sheet.layout is not None:
                continue
            if sheet in self.jobs:
                prev, task = self.jobs[sheet]
                if prev.image.size == sheet.image.size:
                    continue
                if task.cancel():
                    prev.image = None
            self.schedule(sheet)
        if self.library:
            self.look(frame)

    def select(self, frame, box):
        """Always something to send: (prompt, pictures, note). `note` says what is missing, or is empty."""
        self.circled = None
        if self.library:
            if not similar(self.last, frame):              # circled before this view was looked at
                self.observe(frame)
            found = self._original(frame, box)
            if found:
                text, pics, note = found
                self.focused = True
                return ASK + text, pics, note
        found = self._worksheet(frame, box)
        if not found and self.jobs:
            # Circled right after scrolling: give the pending text recognition a moment instead of
            # falling back. The camera has its own thread, so nothing is missed meanwhile.
            wait([f for _, f in self.jobs.values()], timeout=WAIT)
            self.collect()
            found = self._worksheet(frame, box)
        if found:
            text, pics, partial = found
            if self.known:                                 # its problem list says nothing about this page: a number
                text = re.sub(r"^(\D*?)第 \S+ 题。", r"\1" + UNNUMBERED, text)       # read off the screen is no proof
            if len(pics) >= 4:
                # Keep the screen plus the three most relevant sections (stem and parts come first).
                pics = pics[:3] + [pics[-1]] if self.focused else pics[:4]
            note = "只含已看到的部分" if partial else ""
            return text, pics, note
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for bounds, sheet, _, width in self.book.visible if similar(self.last, frame) else ():
            if bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]:
                now = screen(frame, box, bounds)
                if sheet.image.height > 1.15 * now.height * width / now.width:
                    return (ASK + "没认出是哪一题，先附上已经看过的这一页。", [*images([sheet.image])[:3], now],
                            "没认出是哪一题，发的是已经看过的这一页")
        before = None
        if self.library and self.recent:                   # writing space, nothing printed in sight
            try:
                before = self.finder.submit(self.before).result(timeout=WAIT)
            except Exception:  # noqa: BLE001 - then it goes without
                traceback.print_exc()
        if before:
            return ASK + "没认出是哪一题，附上刚才看的那道。", [before, screen(frame, box)], "没认出是哪一题，附了刚才看的那道"
        return ASK + "没认出是哪一题。", [screen(frame, box)], "没认出是哪一题，发的是当前整屏"

    def before(self):
        """In `finder`: the problem on the last page that was found, when it fits one picture."""
        place, middle = self.recent
        for p in place.paper.under(place.page, middle, middle)["problems"]:
            if p["cuts"] and sum(b - a for _, a, b in p["cuts"]) <= 1650:
                return cut(place.paper.path, tuple(map(tuple, p["cuts"])))
        return None

    def _worksheet(self, frame, box):
        self.focused = False
        self.collect(refresh=False)
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        # Never re-search a document or wait for OCR at the trigger.
        visible = getattr(self.book, "visible", [])
        if similar(self.last, frame):
            for (l, t, r, b), sheet, dy, width in visible:
                if l <= x < r and t <= y < b:
                    nearby = copy.copy(self.book)
                    nearby.sheets = [
                        s for s in self.related.get(sheet, []) if s.layout is not None
                    ] or [s for s in self.book.sheets[-6:] if s.layout is not None]
                    cy = dy + (y - t) * width / (r - l)
                    if sheet.layout is None and sheet in self.prefix:
                        layout = self.prefix[sheet]
                        if any(n and yy > cy for yy, _, n, _ in layout.titles):
                            sheet = copy.copy(sheet)
                            sheet.layout = layout
                            nearby.sheets.append(sheet)
                    if sheet in nearby.sheets:
                        try:
                            text, pics, local = worksheet_pack(
                                nearby, sheet, dy + (y - t) * width / (r - l)
                            )
                        except ValueError:
                            break
                        if (
                            local
                            and sheet in self.single
                            and len(pics) == 1
                            and "材料提示：只含已看过的范围，大题末尾未确认。" in text
                        ):
                            # Confirm substantial white space below this answer,
                            # and keep all visible ink including overhanging ascenders.
                            im = sheet.image
                            tail = np.asarray(
                                im.crop(
                                    (
                                        im.width // 12,
                                        int(im.height * 0.90),
                                        im.width * 11 // 12,
                                        im.height,
                                    )
                                ).convert("L")
                            )
                            if (tail < 170).mean() < 0.001 and dy + (y - t) * width / (
                                r - l
                            ) < 0.78 * im.height:
                                pics = [im.copy()]
                                text = text.replace(
                                    "只含已看过的范围，大题末尾未确认",
                                    "按独立编号题及页尾留白选取已见整页，未见部分无法补全",
                                )
                                local = False
                        pics.append(screen(frame, box, (l, t, r, b)))
                        self.focused = True
                        return ASK + text, pics, local
                    break
        return None

    def close(self):
        if self.seen:
            end = time.monotonic() + 3 * WAIT              # the pages still being read are kept too
            while self.jobs and time.monotonic() < end:
                wait([f for _, f in self.jobs.values()], timeout=1)
                self.collect()
            for sheet in self.book.sheets:
                self.keep(sheet)
            self.disk.shutdown(wait=True)
            self.saved.clear(), self.quiet.clear(), self.recalls.clear()
        if self.finder:
            for _, _, future, *_ in self.views:
                future.cancel()
            self.finder.submit(self.library.close)
        self.worker.shutdown(wait=True, cancel_futures=not self.finder)
        if self.finder:
            self.finder.shutdown(wait=True)
            self.views = []
        self.jobs.clear()
        self.related.clear()
        self.single.clear()
        self.prefix.clear()
        self.signature = ()
        self.last = None
        self.book.clear()
