"""Synthetic worksheet with a revision, scrolling and a prior problem reference."""

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from capture import Laser, screen as shown
from context_pack import assemble
from delivery import packet
from notebook import Notebook


def note_font():
    font = Path(os.environ.get("WINDIR", "Windows")) / "Fonts/segoepr.ttf"
    return ImageFont.truetype("segoepr.ttf" if font.exists() else "timesi.ttf", 35)


def sheet():
    pic = Image.new("RGB", (1140, 2130), "white")
    pen = ImageDraw.Draw(pic)
    serif = ImageFont.truetype("times.ttf", 32)
    bold = ImageFont.truetype("timesbd.ttf", 32)
    note = note_font()
    for y, text in [
        (20, "SIMULATED WORKSHEET   /   Linear algebra"),
        (92, "1. Prove that AA^T is symmetric."),
        (347, "2. Consider the following real matrix A."),
        (567, "(a) Find the eigenvalues of A^T A and check their signs."),
        (977, "(b) Give an orthonormal eigenbasis of A^T A."),
        (1420, "(c) Now study AA^T, recalling Problem 1."),
        (1900, "3. Find an inverse by row reduction."),
    ]:
        pen.text((95 if text.startswith("(") else 62, y), text, font=bold, fill="#14181c")
    for y, text in [
        (434, "A  =  [ 3    4    0 ]"),
        (480, "        [ 0    0    2 ]"),
        (633, "Use the characteristic polynomial to justify your answer."),
        (1042, "Order the corresponding eigenvalues from largest to smallest."),
        (1480, "How are these eigenvalues related to those in part (a)?"),
    ]:
        pen.text((136, y), text, font=serif, fill="black")
    for y, text in [
        (174, "(AA^T)^T = (A^T)^T A^T = AA^T"),
        (709, "A^T A = [9,12,0 ; 12,16,0 ; 0,0,4]"),
        (814, "values: 25, 4, 1 ?"),
        (1110, "v1 = (3/5, 4/5, 0)"),
        (1205, "v2 = (0, 0, 1)"),
        (1298, "v3 = (-4/5, 3/5, 0)"),
        (1589, "AA^T = [25,0 ; 0,4]"),
        (1701, "Where did the zero go?"),
    ]:
        pen.text((166, y), text, font=note, fill="#164586")
    return pic


def replay(with_focus=False):
    page = sheet()
    book = Notebook()

    def screen(y):
        return page.crop((0, y, page.width, y + 900))

    for y in [0, 0, 520, 1000, 520, 0]:
        book.observe(screen(y))
    pen = ImageDraw.Draw(page)
    pen.rectangle((128, 803, 840, 890), fill="white")
    pen.text((166, 814), "Revised: 25, 4, 0", font=ImageFont.truetype("timesi.ttf", 37), fill="#176442")
    for y in (0, 520, 1000, 1230):
        book.observe(screen(y))
    idle = screen(1230)
    active = idle.copy()
    draw = ImageDraw.Draw(active)
    # Center on “zero” in the revised worksheet, accounting for font fallback.
    note = note_font()
    x = round(166 + note.getlength("Where did the ") + note.getlength("zero") / 2)
    _, top, _, bottom = note.getbbox("zero")
    y = 1701 - 1230 + (top + bottom) // 2
    draw.ellipse((x-43, y-42, x+43, y+42), outline="#ec1323", width=14)
    draw.ellipse((x-38, y-37, x+38, y+37), outline="white", width=4)
    laser = Laser()
    (hit,) = [
        h for i, im in enumerate([idle, active, active, idle, idle]) if (h := laser.feed(im, 0.2 * i))
    ]
    text, pics, local = assemble(book, *hit)
    if with_focus:
        pics.append(shown(*hit))
        text = "我卡在蓝框这里了。" + text
    return book, (text, pics, local)


def demo():
    book, (text, pics, _local) = replay(with_focus=True)
    print(f"模拟回放 · 缓存 {len(book.sheets)} 个页面区域，输出 {len(pics)} 张图，未发送")
    print(text)
    print(packet("【模拟练习】" + text, pics))
    book.clear()
