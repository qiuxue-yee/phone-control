"""Makes the pictures of the front page: python docs/demo/build.py   (needs LaTeX, ffmpeg and Microsoft Edge)

demo-circle.gif shows what study really does with problem.tex, a practice set written for this. No iPad is involved: the
iPad's screen, the pen strokes and the red laser circle are drawn here and saved as a video. From there on it is the
program's own path, offline: decode the video, notice the circle, find the page in a (made-up) Goodnotes backup, cut the
whole problem out of the original PDF. That cut is the picture in the chat window. The rest is drawn (scenes.html),
including the explanation in the chat, which was written by hand. demo-tidy.gif is drawn from beginning to end.

    --keep DIR   also leave the video, the program's packet and still frames in DIR
"""
import argparse
import base64
import io
import json
import queue
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ASSETS = HERE.parent / "assets"
sys.path[:0] = [str(ROOT), str(ROOT / "study"), str(ROOT / "study" / "kit")]

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

NAME = "Practice set"
W, H = 2360, 1640                                         # an 11-inch iPad, landscape
PAGE, LEFT, BAR = 4.95, 70, 150                           # pixels per point; points cut off on the left; the tab bar
FPS = 20


def screen(doc, top):
    """The iPad's screen: the notebook scrolled down by TOP points, with a few lines written into it."""
    from paper import render

    page = render(doc[0], PAGE)
    pen = ImageDraw.Draw(page)
    hand = ImageFont.truetype("segoepr.ttf", 78)
    at = lambda text: doc[0].search_for(text)[0]
    a, b = at("Find the top of the hill"), at("For which")
    pen.text((a.x0 * PAGE, (a.y1 + 2) * PAGE), "y' = 3x² − 3 = 0,   x = −1 or 1", font=hand, fill="#222")
    pen.text((b.x0 * PAGE, (b.y1 + 2) * PAGE), "c > 0  ?", font=hand, fill="#222")
    mark = b.x0 + 24, b.y1 + 17                           # the middle of what is circled, in points
    frame = Image.new("RGB", (W, H), "white")
    frame.paste(page.crop((round(LEFT * PAGE), round(top * PAGE), round(LEFT * PAGE) + W, round(top * PAGE) + H - BAR)), (0, BAR))
    pen = ImageDraw.Draw(frame)
    pen.line((0, BAR, W, BAR), fill="#999", width=3)
    pen.text((W // 2, BAR // 2), NAME, font=ImageFont.truetype("arial.ttf", 48), fill="#222", anchor="mm")
    x, y = (mark[0] - LEFT) * PAGE, (mark[1] - top) * PAGE + BAR
    return frame, (x - 235, y - 88, x + 235, y + 88)


def laser(frame, box, angle):
    f = frame.copy()
    pen = ImageDraw.Draw(f)
    for inset, color, width in ((0, "#ffbaba", 22), (4, "#ea1424", 14), (9, "#fffafa", 4)):
        pen.arc((box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset), -100, -100 + angle, fill=color, width=width)
    return f


def record(doc, path):
    """The made-up screen recording: scroll until problem 2 has lost its first lines, stay, circle the step, let the circle fade."""
    import av

    frames = [screen(doc, top)[0] for top in (0, 0, 60, 120, 180, 230)] + [screen(doc, 265)[0]] * 45
    still, box = screen(doc, 265)
    frames += [laser(still, box, a) for a in range(30, 361, 30)] + [laser(still, box, 360)] * 5 + [still] * 40
    with av.open(str(path), "w") as out:
        s = out.add_stream("libx264", rate=30, options={"crf": "12"})
        c = s.codec_context
        c.width, c.height, c.pix_fmt = W, H, "yuv420p"
        for f in frames:
            for p in s.encode(av.VideoFrame.from_image(f)):
                out.mux(p)
        for p in s.encode():
            out.mux(p)
    return still, box


def program(video, library, out):
    """study's own path from here on: video_replay.decode, the laser detector, the page finder, the cut."""
    from capture import Laser
    from delivery import packet
    from live import StableFrames, process_frame
    from prepared import Prepared
    from video_replay import decode

    stream, sent = Prepared(library), []
    events = queue.Queue(8)
    detector, stable = Laser(), StableFrames(events)

    def drain():
        while not events.empty():
            image, box, _ = events.get()
            if box is None:
                stream.observe(image)
                for _, _, found, *_ in stream.views:
                    found.result(timeout=60)
            else:
                prompt, images, note = stream.select(image, box)
                sent.append((prompt, images, box, packet(prompt, images, out)))
    try:
        for t, image in decode(video):
            process_frame(detector, stable, events, image, t)
            drain()
        stable.flush(0, force=True)
        drain()
    finally:
        stream.close()
    if len(sent) != 1:
        sys.exit(f"one circle was drawn, {len(sent)} were noticed")
    return sent[0]


def url(image):
    data = io.BytesIO()
    image.convert("L").save(data, "PNG")
    return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()


def film(page, scene, seconds, target, work):
    folder = work / scene
    folder.mkdir()
    for n in range(round(seconds * FPS)):
        page.evaluate("([s, t]) => draw(s, t)", [scene, n / FPS])
        page.screenshot(path=folder / f"{n:04}.png")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(folder / "%04d.png"), "-filter_complex",
                    "split[a][b];[a]palettegen=max_colors=28:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                    "-loop", "0", str(target)], check=True)
    print(target.name, round(target.stat().st_size / 1e6, 2), "MB")


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--keep", type=Path)
    keep = args.parse_args().keep
    import outline
    import pages
    from fixtures import backup
    from paper import read
    from playwright.sync_api import sync_playwright

    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp, mock.patch.object(outline, "KEPT", Path(temp) / "outlines"):
        work = Path(temp)
        subprocess.run(["pdflatex", "-interaction=batchmode", f"-output-directory={work}", str(HERE / "problem.tex")],
                       check=True, stdout=subprocess.DEVNULL)
        pdf = work / "problem.pdf"
        drive = work / "GoodNotes"
        drive.mkdir()
        backup(drive / f"{NAME}.goodnotes", pdf.read_bytes(), [{"source": 1, "strokes": [[(180, 400), (260, 402)]]}])
        pages.refresh(work / "pages", [drive])
        with read(pdf) as doc:
            still, box = record(doc, work / "screen.mp4")
        library = pages.Library(work / "pages")
        prompt, images, found, folder = program(work / "screen.mp4", library, work / "packet")
        library.close()
        print(prompt)
        print("circle drawn at", [round(v) for v in box], "noticed at", [round(v) for v in found], "pictures", [i.size for i in images])

        scale = 2                                          # the cut is drawn at two pixels per point
        data = {"screen": url(still), "cut": url(images[0]), "cutSize": [images[0].width / scale, images[0].height / scale],
                "circle": [v / W for v in box], "aspect": H / W}
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            page = browser.new_page(viewport={"width": 1200, "height": 700}, device_scale_factor=1)
            page.goto((HERE / "scenes.html").as_uri())
            page.evaluate("d => setup(d)", data)
            for scene, name in (("circle", "demo-circle.gif"), ("tidy", "demo-tidy.gif")):
                size = page.evaluate("s => size(s)", scene)
                page.set_viewport_size({"width": size[0], "height": size[1]})
                film(page, scene, size[2], ASSETS / name, work)
            page.set_viewport_size({"width": 1280, "height": 640})
            page.evaluate("() => draw('social', 0)")
            page.screenshot(path=ASSETS / "social-preview.png")
            browser.close()
        if keep:
            import shutil
            keep.mkdir(parents=True, exist_ok=True)
            shutil.copy2(work / "screen.mp4", keep)
            shutil.copy2(pdf, keep)
            shutil.copytree(folder, keep / "packet", dirs_exist_ok=True)
            (keep / "result.json").write_text(json.dumps({"prompt": prompt, "circle": found}, ensure_ascii=False), encoding="utf-8")
            for scene, times in (("circle", (0.5, 2.0, 3.4, 5.0, 7.0, 9.5)), ("tidy", (2.0, 4.6, 5.6, 6.6, 8.0, 9.5))):
                for t in times:
                    shutil.copy2(work / scene / f"{round(t * FPS):04}.png", keep / f"{scene}-{t:04.1f}s.png")


if __name__ == "__main__":
    main()
