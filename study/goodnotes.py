"""A Goodnotes backup (.goodnotes) as pages: the PDF page underneath, the handwriting, and both together.

    book = read("Mock 2.goodnotes")
    book.pages[0].pdf, .source        which imported PDF this page shows, and its page number there (None: blank paper)
    book.pages[0].strokes             the handwriting in PDF points: [(x, y), ...] per stroke, with colour and width
    book.originals()                  {id: bytes} the imported PDFs, without any handwriting
    book.compose("out.pdf")           every page with its handwriting, in the book's order
    find("mock 2")                    the backups of that name on Google Drive

The format is not documented. A .goodnotes file is a zip: `attachments/<id>` are the imported PDFs and pictures,
`index.attachments.pb` names them, `index.events.pb` lists the pages (their order, which PDF page lies underneath,
which were deleted), `notes/<id>` holds what was written on one page. The messages are protobuf, read here without
a schema. A note's id is its page's id with the last byte plus one (FF becomes 00, nothing carries over).

Nothing is dropped in silence: handwriting that belongs to no page, a missing attachment or a message that does not
parse raises Unreadable (export that one book as a PDF instead); objects of an unknown kind are counted per page in
`book.unknown`.
"""
from __future__ import annotations

import ctypes
import math
import re
import string
import struct
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz


class Unreadable(ValueError):
    """This backup cannot be read completely."""


# ---------------------------------------------------------------- protobuf and LZ4
def _varint(b: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        c = b[i]
        i += 1
        n |= (c & 127) << shift
        if c < 128:
            return n, i
        shift += 7


def _fields(b: bytes) -> list[tuple[int, object]]:
    """(number, value) of every field of a message: int for a varint, bytes for the other wire types."""
    out, i = [], 0
    while i < len(b):
        key, i = _varint(b, i)
        kind = key & 7
        if kind == 0:
            value, i = _varint(b, i)
        else:
            if kind == 2:
                size, i = _varint(b, i)
            elif kind in (1, 5):
                size = 8 if kind == 1 else 4
            else:
                raise Unreadable(f"不认识的数据类型 {kind}")
            value = b[i:i + size]
            i += size
            if len(value) != size:
                raise Unreadable("数据不完整")
        out.append((key >> 3, value))
    return out


def _message(b: bytes) -> dict[int, object]:
    return dict(_fields(b))


def _messages(b: bytes) -> list[dict[int, object]]:
    """A file of messages, each with its length in front."""
    out, i = [], 0
    while i < len(b):
        size, i = _varint(b, i)
        out.append(_message(b[i:i + size]))
        i += size
    return out


def _float(b) -> float:
    return struct.unpack("<f", b)[0] if b else 0.0


def _floats(b) -> dict[int, float]:
    return {k: _float(v) for k, v in _fields(b or b"") if isinstance(v, bytes) and len(v) == 4}


def _lz4(src: bytes, out: bytearray) -> None:
    """One raw LZ4 block, appended to OUT (matches may reach back into what is already there)."""
    i = 0
    while i < len(src):
        token = src[i]
        i += 1
        size = token >> 4
        if size == 15:
            while True:
                size += src[i]
                i += 1
                if src[i - 1] != 255:
                    break
        out += src[i:i + size]
        i += size
        if i >= len(src):
            return
        back = src[i] | src[i + 1] << 8
        i += 2
        size = token & 15
        if size == 15:
            while True:
                size += src[i]
                i += 1
                if src[i - 1] != 255:
                    break
        size += 4
        at = len(out) - back
        if back >= size:
            out += out[at:at + size]
        else:                                              # the match runs into its own output: it repeats
            out += (bytes(out[at:]) * (size // back + 1))[:size]


def _unpack(b: bytes) -> bytes:
    """Apple's LZ4 framing: bv41 = a packed block, bv4- = a plain one, bv4$ = the end."""
    out, i = bytearray(), 0
    while i < len(b):
        mark = b[i:i + 4]
        if mark == b"bv41":
            size = struct.unpack_from("<I", b, i + 8)[0]
            _lz4(b[i + 12:i + 12 + size], out)
            i += 12 + size
        elif mark == b"bv4-":
            size = struct.unpack_from("<I", b, i + 4)[0]
            out += b[i + 8:i + 8 + size]
            i += 8 + size
        elif mark == b"bv4$":
            break
        else:
            raise Unreadable(f"不认识的压缩方式 {mark!r}")
    return bytes(out)


# ---------------------------------------------------------------- one page
@dataclass
class Stroke:
    points: list[tuple[float, float]]   # curved: start, then control and end point of each quadratic piece; else a polyline
    color: tuple[float, float, float]
    opacity: float
    width: float
    curved: bool = True


@dataclass
class Page:
    number: int                         # 1, 2, 3... in the book
    pdf: str | None                     # the imported PDF underneath (None: Goodnotes paper)
    source: int | None                  # its page number there
    width: float                        # PDF points
    height: float
    strokes: list[Stroke] = field(default_factory=list)
    pictures: list[tuple[tuple[float, float, float, float], str]] = field(default_factory=list)   # (box, attachment)


PEN = 1.6                               # drawn width of a stroke per unit of pressure, fitted on Goodnotes' own exports


def _pen(b: bytes) -> tuple[list[list[tuple[float, float]]], float]:
    """What the pen wrote: lines (each a start, then control and end point of every piece) and their width.
    Two layouts are known."""
    data = _unpack(b)
    end = data.index(b"\0", 8)
    kind, at = data[8:end], end + 1

    def array(code: str, each: int = 1) -> tuple:
        nonlocal at
        size = struct.unpack_from("<I", data, at)[0] * each
        got = struct.unpack_from(f"<{size}{code}", data, at + 4)
        at += 4 + struct.calcsize(code) * size
        return got

    if kind.startswith(b"vA(v)A(u)A(u)"):                  # handwriting: x, y, pressure, tilt; then nine numbers per
        at += 2                                            # piece: control x, y, pressure, end x, y, pressure, ...
        array("H")
        start, rest = array("f"), array("f")
        if len(rest) % 9:
            raise Unreadable("笔画的数据长度不对")
        press = [*start[2:3], *rest[5::9]]
        line = [start[:2]] + [rest[i + k:i + k + 2] for i in range(0, len(rest), 9) for k in (0, 3)]
        return ([line] if start else []), PEN * sum(press) / max(1, len(press))
    if kind.startswith(b"vuA(v)A(S(uu))A(S(uuuu))"):       # a path of even width
        width = struct.unpack_from("<f", data, at + 2)[0]
        at += 6
        steps, starts, pieces = array("H"), array("f", 2), array("f", 4)
        lines, a, b = [], 0, 0
        for k in steps:
            if k == 0:                                     # the pen comes down
                lines.append([starts[a:a + 2]])
                a += 2
            elif k == 1 and lines:
                lines[-1] += [pieces[b:b + 2], pieces[b + 2:b + 4]]
                b += 4
            else:
                return [], 0.0
        return lines, width
    return [], 0.0


def _xy(b) -> tuple[float, float]:
    v = _floats(b)
    return v.get(1, 0.0), v.get(2, 0.0)


def _shape(b: bytes) -> tuple[list[tuple[float, float]], float, bool]:
    """A shape Goodnotes straightened: (points, width, curved). 1 = corners of a line or polygon, 2 = an arc
    (start, control, end), 3 = a rectangle (centre, width and height), 4 = an ellipse (centre, radii, angle)."""
    points, width, curved = [], 1.3, False
    for k, v in _fields(b):
        if k == 15 and isinstance(v, bytes) and len(v) == 4:
            width = _float(v)
        elif k == 1:
            points += [_xy(p) for n, p in _fields(v) if n == 1]
        elif k == 2:
            points, curved = [_xy(p) for _, p in _fields(v)], True
        elif k == 3:
            m = _message(v)
            (x, y), (w, h) = _xy(m[1]), _xy(m[2])
            points = [(x + p * w / 2, y + q * h / 2) for p, q in ((-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1))]
        elif k == 4:
            m = _message(v)
            (x, y), (rx, ry), turn = _xy(m[1]), _xy(m[2]), _float(m.get(3))
            c, s = math.cos(turn), math.sin(turn)
            ring = [(rx * math.cos(t * math.pi / 24), ry * math.sin(t * math.pi / 24)) for t in range(49)]
            points = [(x + p * c - q * s, y + p * s + q * c) for p, q in ring]
    return points, width, curved


def _written(data: bytes, page: Page, scale: float) -> int:
    """Put what a note file holds onto PAGE; returns how many objects are of a kind not known here."""
    unknown, head = 0, {}
    for m in _messages(data):
        picture = m.get(1)
        if 7 not in m and not (isinstance(picture, bytes) and len(picture) > 60):
            head = m                                       # each object: a head, then its content
            continue
        if 3 in head:                                      # erased
            continue
        if 7 not in m:
            box = _message(picture)
            try:
                corner, size = (_floats(_message(box[2])[k]) for k in (1, 2))
                x, y, w, h = (scale * v for v in (corner.get(1, 0), corner.get(2, 0), size[1], size[2]))
                page.pictures.append(((x, y, x + w, y + h), box[4].decode()))
            except (KeyError, TypeError, ValueError):
                unknown += 1
            continue
        content = _message(m[7])
        color = _floats(content.get(4))
        look = ((color.get(1, 0.0), color.get(2, 0.0), color.get(3, 0.0)), color.get(4, 1.0))
        moved = _floats(content.get(6))                    # with the lasso
        dx, dy = moved.get(1, 0.0), moved.get(2, 0.0)
        lines, width = _pen(content[2]) if (content.get(2) or b"")[:3] == b"bv4" else ([], 0.0)
        if lines:
            page.strokes += [Stroke([((x + dx) * scale, (y + dy) * scale) for x, y in xy], *look, width * scale)
                             for xy in lines]
        elif content.get(9):
            xy, width, curved = _shape(content[9])
            if len(xy) < 2:
                unknown += 1
                continue
            page.strokes.append(Stroke([((x + dx) * scale, (y + dy) * scale) for x, y in xy], *look, width * scale, curved))
        else:
            unknown += 1
    return unknown


# ---------------------------------------------------------------- the book
@dataclass
class Book:
    path: Path
    pages: list[Page]
    unknown: dict[int, int]             # page number -> objects that were not drawn
    files: dict[str, str]               # attachment id -> its path in the zip

    def attachment(self, id_: str) -> bytes:
        with zipfile.ZipFile(self.path) as z:
            return z.read(self.files[id_])

    def originals(self) -> dict[str, bytes]:
        """The imported PDFs in the order they appear in the book."""
        return {i: self.attachment(i) for i in dict.fromkeys(p.pdf for p in self.pages if p.pdf)}

    def compose(self, out) -> None:
        """One PDF of the whole book: every page with its handwriting."""
        sources = {i: fitz.open(stream=b, filetype="pdf") for i, b in self.originals().items()}
        with fitz.open() as doc:
            for p in self.pages:
                page = doc.new_page(width=p.width, height=p.height)
                if p.pdf:
                    page.show_pdf_page(page.rect, sources[p.pdf], p.source - 1)
                for box, id_ in p.pictures:
                    page.insert_image(fitz.Rect(box), stream=self.attachment(id_), keep_proportion=False)
                draw(page, p.strokes)
            doc.save(out, garbage=3, deflate=True)
        for d in sources.values():
            d.close()


def draw(page, strokes: list[Stroke]) -> None:
    if not strokes:
        return
    shape = page.new_shape()
    for s in strokes:
        pts = [fitz.Point(p) for p in s.points]
        if not s.curved:
            shape.draw_polyline(pts)
        elif len(pts) < 3:
            shape.draw_line(pts[0], pts[0] + (.1, 0))      # a dot
        else:
            for a, c, b in zip(pts[::2], pts[1::2], pts[2::2]):
                shape.draw_bezier(a, a + (c - a) * 2 / 3, b + (c - b) * 2 / 3, b)
        shape.finish(color=[min(1, max(0, c)) for c in s.color], width=max(s.width, .4), lineCap=1, lineJoin=1,
                     closePath=False, stroke_opacity=s.opacity)
    shape.commit()


def _note_of(page_id: str) -> str:
    h = page_id.replace("-", "").upper()
    h = h[:30] + format((int(h[30:], 16) + 1) & 255, "02X")
    return "notes/" + "-".join((h[:8], h[8:12], h[12:16], h[16:20], h[20:]))


def read(path) -> Book:
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as z:
            return _read(path, z)
    except (zipfile.BadZipFile, KeyError, IndexError, struct.error, UnicodeDecodeError, fitz.FileDataError) as e:
        raise Unreadable(f"{path.name} 读不了（{type(e).__name__}: {e}）") from e


def _read(path: Path, z: zipfile.ZipFile) -> Book:
    names = set(z.namelist())
    files = {m[1].decode(): m[2].decode() for m in _messages(z.read("index.attachments.pb"))}
    papers, listed, deleted = {}, {}, []
    for m in _messages(z.read("index.events.pb")):
        id_ = m[1].decode()
        if 2 in m:                                         # what lies under a page: a PDF page, or plain paper
            under = _message(m[2])
            size = _floats(under.get(8))
            papers[id_] = (under.get(4, b"").decode(), under.get(5, 0), size.get(1, 0.0), size.get(2, 0.0))
        elif 54 in m:
            page = _message(m[54])
            listed[id_] = (_message(page[4])[1], _message(page[3])[1].decode())
        elif 56 in m:
            listed.pop(id_, None)
            deleted.append(id_)
    sizes: dict[str, list] = {}
    pages, unknown = [], {}
    for n, (id_, (_, paper)) in enumerate(sorted(listed.items(), key=lambda t: t[1][0]), 1):
        if paper not in papers:
            raise Unreadable(f"{path.name} 第 {n} 页的底图找不到")
        pdf, source, width, height = papers[paper]
        if pdf:
            if files.get(pdf) not in names:
                raise Unreadable(f"{path.name} 第 {n} 页的原 PDF 不在备份里")
            if pdf not in sizes:
                with fitz.open(stream=z.read(files[pdf]), filetype="pdf") as doc:
                    sizes[pdf] = [(p.rect.width, p.rect.height) for p in doc]
            w, h = sizes[pdf][source - 1]
        else:
            w, h = (width, height) if width else (612.0, 792.0)
        page = Page(n, pdf or None, source if pdf else None, w, h)
        note = _note_of(id_)
        if note in names and z.getinfo(note).file_size:
            missed = _written(z.read(note), page, w / width if width else 1.0)
            if missed:
                unknown[n] = missed
            for _, picture in page.pictures:
                if files.get(picture) not in names:
                    raise Unreadable(f"{path.name} 第 {n} 页的图片不在备份里")
        pages.append(page)
    if not pages:
        raise Unreadable(f"{path.name} 里没有页")
    known = {_note_of(i) for i in [*listed, *deleted]}
    for name in sorted(names - known):
        if name.startswith("notes/") and z.getinfo(name).file_size:
            stray = Page(0, None, None, 1, 1)
            if _written(z.read(name), stray, 1.0) or stray.strokes or stray.pictures:
                raise Unreadable(f"{path.name} 有一页手写对不上任何一页")
    return Book(path, pages, unknown, files)


# ---------------------------------------------------------------- finding a backup by its name
DRIVE_APP = Path(r"C:\Program Files\Google\Drive File Stream")
ACCOUNT = "cmu.edu"                     # with several Google accounts on this computer: the one the iPad backs up to now


def _label(letter: str) -> str:
    text = ctypes.create_unicode_buffer(256)
    ctypes.windll.kernel32.GetVolumeInformationW(f"{letter}:\\", text, 256, None, None, None, None, 0)
    return text.value


def _on_drive() -> list[Path]:
    """The GoodNotes folder of every Google Drive that is mounted; only ACCOUNT's when it is there."""
    found = []
    for letter in string.ascii_uppercase:
        for mine in ("我的云端硬盘", "My Drive"):
            folder = Path(f"{letter}:/{mine}/GoodNotes")
            try:
                if folder.is_dir():
                    found.append((ACCOUNT in _label(letter), folder))
            except OSError:                                # an empty card reader, a locked disk
                pass
    return [f for mine, f in found if mine] or [f for _, f in found]


def folders(wait: float = 60) -> list[Path]:
    """Where the backups are. Google Drive is started when it is not running; reading only, nothing is changed."""
    found = _on_drive()
    if found or not wait:
        return found
    version = lambda f: [int(n) for n in re.findall(r"\d+", f.parent.name)]
    apps = sorted(DRIVE_APP.glob("*/GoogleDriveFS.exe"), key=version)
    if not apps:
        return []
    subprocess.Popen([str(apps[-1])], creationflags=0x08 | 0x200)          # on its own, no window
    end = time.monotonic() + wait
    while not found and time.monotonic() < end:
        time.sleep(2)
        found = _on_drive()
    return found


def find(name: str, where: list[Path] | None = None) -> list[Path]:
    """Backups called NAME, newest first; none with exactly this name: those with NAME in theirs.
    Case, spaces and punctuation do not matter."""
    plain = lambda text: re.sub(r"[\W_]+", "", text.casefold())
    want = plain(re.sub(r"\.goodnotes$", "", name.strip(), flags=re.I))
    if not want:
        return []
    every = [f for folder in (folders() if where is None else where) for f in folder.rglob("*.goodnotes")]
    same = [f for f in every if plain(f.stem) == want] or [f for f in every if want in plain(f.stem)]
    return sorted(same, key=lambda f: -f.stat().st_mtime)
