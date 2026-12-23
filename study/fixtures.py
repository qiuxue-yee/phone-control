"""Made-up material for the tests: an exam with its answers, screen frames with laser circles, a Goodnotes backup.
Never connect to an existing browser."""

import random
import struct
import zipfile

from PIL import ImageDraw

from paper import read, render

def exam(path, answers=False, shift=0, seed=7):
    """Practice Final: 40 points and a bonus. 1 (14): 1.1, 1.2 · 2 (20): 2.1, 2.2, 2.3 bonus, 2.2 sends you to printed
    page 4 · 3 (6): no parts. Printed page numbers start after the cover. SHIFT changes the points of one task, SEED
    the words."""
    import pymupdf as pdf

    rand = random.Random(seed)
    word = lambda: "".join(rand.choice("abcdefghijklmnopqrstuvwxyzABDEFGHKQRSW2345678+=<>") for _ in range(rand.randint(2, 9)))
    text = lambda n: " ".join(["the", *(word() for _ in range(n - 1))]) + "."
    doc = pdf.open()

    def page(number, *rows):
        p = doc.new_page(width=612, height=792)
        if number:
            p.insert_text((72, 48), f"15-000 Practice Final                                Page {number}/4", fontsize=9)
        for y, kind, *rest in rows:
            if kind == "title":
                p.insert_text((72, y), rest[0], fontsize=13, fontname="hebo")
            elif kind == "task":
                points, name, words = rest
                p.insert_text((30, y), points, fontsize=10)
                p.insert_text((72, y), f"Task {name}", fontsize=10, fontname="hebo")
                p.insert_text((118, y), words, fontsize=10)
            else:
                p.insert_text((90, y), rest[0], fontsize=10, fontname="cour" if kind == "code" else "helv",
                              color=(0, 0, .8) if kind == "answer" else (0, 0, 0))

    def body(y, lines, kind="text"):
        return [(y + 14 * k, kind, text(6) if kind == "text" else f"{'  ' * (k % 3)}{text(4).lower()[:-1]};") for k in range(lines)]

    said = lambda y, words: [(y, "answer", "Solution " + words)] if answers else []
    page(0, (90, "title", "15-000 Practice Final" + (" (Solutions)" if answers else "")), (130, "text", "Total: 40 points"),
         *body(170, 6))
    page(1, (80, "title", "1  Short Questions (14 points)"), *body(100, 3), (160, "task", "4pts", "1.1", text(8)), *body(176, 4),
         *said(250, "n + 1"), (400, "task", "10pts", "1.2", text(8)), *body(416, 6), *said(520, "yes"))
    page(2, (80, "title", "2  Queues (20 points)"), *body(100, 3), (160, "task", "8pts", "2.1", text(8)), *body(176, 3),
         *said(230, "O(n)"), (270, "task", f"{12 + shift}pts", "2.2", "The interface is reported on page 4 of this exam."),
         *body(290, 5), *body(375, 26))
    page(3, (80, "task", "2 (bonus)", "2.3", text(8)), *body(96, 4), (300, "title", "3  Proof (6 points)"), *body(320, 7),
         *said(440, "by induction"))
    page(4, (80, "title", "Reference: the queue interface"), *body(110, 20, "code"))
    doc.save(path)
    doc.close()
    return path


def frames(doc):
    """The screen over task 2.2 while someone circles in it."""
    im = render(doc[2], 3, (80, 365, 540, 710))
    pen = ImageDraw.Draw(im)
    pen.text((600, 508), "i <= n ?", fill="blue", font_size=30)
    pen.text((260, 205), "old red", fill="red", font_size=30)
    yield im
    for angle in (120, 260, 360, 360, 360):
        f = im.copy()
        pen = ImageDraw.Draw(f)
        for inset, color, width in [(0, "#ffbaba", 22), (4, "#ea1424", 14), (9, "#fffafa", 4)]:
            pen.arc(
                (136 + inset, 469 + inset, 810 - inset, 596 - inset), 0, angle, fill=color, width=width
            )
        yield f
    yield im
    yield im


def answered(path, original):
    """ORIGINAL with a scratch page put in and something written in 2.1 and 2.2."""
    with read(original) as doc:
        for box in ((240, 236, 300, 250), (240, 549, 330, 570)):
            doc[2].draw_bezier(box[:2], (box[0] + 20, box[3] + 9), (box[2] - 20, box[1] - 9), box[2:], color=(0, 0, 1), width=2)
            for x in range(int(box[0]), int(box[2]), 5):
                doc[2].draw_circle((x, box[1]), 2, color=(0, 0, 1))
        doc.new_page(pno=2, width=612, height=792).insert_text((75, 80), "my own scratch")
        doc.save(path)


# ---------------------------------------------------------------- a made-up Goodnotes backup (format: goodnotes.py)
def _pb(*fields):
    """A protobuf message from (number, value): int, float, str, bytes, or a list of fields (a message inside)."""
    def varint(n):
        out = bytearray()
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        return bytes(out) + bytes([n])

    out = b""
    for k, v in fields:
        if isinstance(v, int):
            out += varint(k << 3) + varint(v)
        elif isinstance(v, float):
            out += varint(k << 3 | 5) + struct.pack("<f", v)
        else:
            v = _pb(*v) if isinstance(v, list) else v.encode() if isinstance(v, str) else v
            out += varint(k << 3 | 2) + varint(len(v)) + v
    return out


def _delimited(*messages):
    return b"".join(_pb((1, m))[1:] for m in messages)      # the length, then the message


def _ink(points, pressure=1.0, packed=True):
    """One pen stroke through POINTS, straight between them."""
    rest = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        rest += [(x0 + x1) / 2, (y0 + y1) / 2, pressure, x1, y1, pressure, 0.0, 0.0, 0.0]
    start = [*points[0], pressure, 0.0]
    raw = b"\0" * 8 + b"vA(v)A(u)A(u)\0" + b"\1\0" + struct.pack("<IH", 1, 0)
    raw += struct.pack(f"<I{len(start)}f", len(start), *start) + struct.pack(f"<I{len(rest)}f", len(rest), *rest)
    if not packed:
        return b"bv4-" + struct.pack("<I", len(raw)) + raw + b"bv4$"
    head, tail = raw[8:-5], raw[-5:]                        # LZ4: one zero, seven more copied from it, the rest as it is
    size = len(head) + len(tail)
    more = b""
    if size >= 15:
        more = b"\xff" * ((size - 15) // 255) + bytes([(size - 15) % 255])
    block = b"\x13\0\x01\0" + bytes([min(size, 15) << 4]) + more + head + tail
    return b"bv41" + struct.pack("<II", len(raw), len(block)) + block + b"bv4$"


def backup(path, pdf, pages, pictures=None, stray=False):
    """Write a .goodnotes file. PDF: the imported PDF's bytes. PAGES, in order: {"source": its page (None: blank paper),
    "strokes": [[(x, y), ...], ...], "erased": the same, "picture": (x, y, w, h, name)}, in PDF points."""
    attachments = {"PDF-1": pdf, **(pictures or {})}
    names = _delimited(*(_pb((1, k), (2, f"attachments/{k}")) for k in attachments))
    events, notes = [], {}
    for n, page in enumerate(pages):
        id_ = f"00000000-0000-0000-0000-{n:010X}FF"         # the last byte is FF: its note ends in 00
        under = [(4, "PDF-1"), (5, page["source"])] if page.get("source") else []
        events.append(_pb((1, f"paper-{n}"), (2, [*under, (8, [(1, 612.0), (2, 792.0)])])))
        events.append(_pb((1, id_), (54, [(3, [(1, f"paper-{n}")]), (4, [(1, f"a{n:03}")])])))
        objects = []
        for erased, lines in ((False, page.get("strokes", [])), (True, page.get("erased", []))):
            for k, line in enumerate(lines):
                objects.append(_pb((1, "s"), *([(3, 1)] if erased else [])))
                objects.append(_pb((7, [(2, _ink(line, packed=k % 2 == 0)), (4, [(1, 0.1), (2, 0.1), (3, 0.6), (4, 1.0)])])))
        if page.get("picture"):
            x, y, w, h, name = page["picture"]
            objects.append(_pb((1, "p")))
            box = [(2, [(1, [(1, float(x)), (2, float(y))]), (2, [(1, float(w)), (2, float(h))])]), (4, name), (9, "-" * 40)]
            objects.append(_pb((1, box)))
        if objects:
            notes[id_[:-2] + "00"] = _delimited(*objects)
    if stray:
        notes["FFFFFFFF-0000-0000-0000-000000000000"] = _delimited(_pb((1, "s")), _pb((7, [(2, _ink([(9, 9), (30, 30)]))])))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("index.attachments.pb", names)
        z.writestr("index.events.pb", _delimited(*events))
        for k, data in attachments.items():
            z.writestr(f"attachments/{k}", data)
        for k, data in notes.items():
            z.writestr(f"notes/{k}", data)
