"""Local PTS playback. Annotations are loaded by the evaluator only after playback."""

import hashlib
import json
import platform
import queue
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import av
import cv2 as cv
import numpy as np
import psutil
from phone_control.frame import diff_score
from phone_control.stream import DECODE_THREADS
from PIL import Image

from capture import Laser
from delivery import packet
from live import StableFrames, process_frame
from paper import RUNS
from prepared import Prepared

clock = time.monotonic
REPLAY = Path(__file__).resolve().parents[1] / "tests" / "replay"   # videos and their <sha256>.json labels


def decoded_frames(path, variant, *args, **kwargs):
    frames = decode(path, variant, *args, **kwargs)
    if variant != "stress":
        yield from frames
        return
    # At most one compressed/jittered frame ahead. Keep consumer order and PTS.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(1) as worker:
        pending = worker.submit(next, frames, None)
        while (frame := pending.result()) is not None:
            pending = worker.submit(next, frames, None)
            yield frame


def decode(path, variant="clean", stats=None, *, changes=False, wanted=None, tracking=None):
    # Match the USB reader's block means on the decoded luma plane. No RGB
    # conversion or rotation of a duplicate. Still emit its original timestamp.
    base = None
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() not in (".mp4", ".mov") or not path.is_file():
        raise ValueError("请选择本地 MP4 或 MOV")
    with (
        path.open("rb") as src,
        av.open(src, options={"protocol_whitelist": "file"}) as video,
    ):
        stream = video.streams.video[0]
        if hasattr(stream, "codec_context"):
            stream.codec_context.thread_type = "SLICE"
            # Match the live decoder's thread budget. FFmpeg's automatic
            # count can retain many decoded full-size frames on a large CPU.
            stream.codec_context.thread_count = DECODE_THREADS
        dt = 1 / float(stream.average_rate or 30)
        start = None
        prev = -dt
        for i, f in enumerate(video.decode(stream)):
            if f.time is not None and start is None:
                start = f.time - prev - dt
            t = prev + dt if f.time is None else max(prev, f.time - start)
            prev = t
            if variant == "stress" and i % 5 == 2:
                if stats is not None:
                    stats["stress_skipped"] += 1
                continue
            if wanted is not None:
                if not wanted:
                    break
                if t < min(wanted) - 1e-6:
                    continue
                wanted.difference_update([s for s in wanted if t >= s - 1e-6])
            if changes and variant == "clean" and f.format.name in ("yuvj420p", "yuv420p"):
                plane = f.planes[0]
                a = np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)[
                    :, : plane.width
                ]
                h, w = plane.height // 8, plane.width // 8
                thumb = cv.resize(a[: h * 8, : w * 8], (w, h), interpolation=cv.INTER_AREA).astype(
                    np.int16
                )
                if (
                    base is not None
                    and base.shape == thumb.shape
                    and not (tracking and tracking())
                    and diff_score(thumb, base, 9) < 0.00015
                ):
                    yield t, None
                    continue
                base = thumb
            if variant == "stress":
                # Keep JPEG conversion in contiguous arrays. Rotation may change JPEG blocks.
                bgr = cv.cvtColor(f.to_ndarray(format="rgb24"), cv.COLOR_RGB2BGR)
                if f.rotation:
                    turn = {90: cv.ROTATE_90_COUNTERCLOCKWISE, 180: cv.ROTATE_180,
                            270: cv.ROTATE_90_CLOCKWISE}[f.rotation % 360]
                    bgr = cv.rotate(bgr, turn)
                encoded = cv.imencode(".jpg", bgr, [cv.IMWRITE_JPEG_QUALITY, 68])[1]
                decoded = Image.fromarray(cv.imdecode(encoded, cv.IMREAD_COLOR_RGB))
                pic = Image.new("RGB", decoded.size, "white")
                pic.paste(decoded, (1 - i % 3, -(i % 2)))
                del bgr, encoded, decoded
            elif f.rotation in (90, -90) and hasattr(f, "to_ndarray"):
                direction = cv.ROTATE_90_COUNTERCLOCKWISE if f.rotation == 90 else cv.ROTATE_90_CLOCKWISE
                pic = Image.fromarray(cv.rotate(f.to_ndarray(format="rgb24"), direction))
            else:
                pic = f.to_image()
                if f.rotation:
                    pic = pic.rotate(f.rotation, expand=True)
            yield t, pic


@contextmanager
def receiver(enabled):
    """With --send: the real dedicated browser, one new chat for the whole replay."""
    if not enabled:
        yield None
        return
    from sender import Sender

    client = Sender()
    client.open()
    try:
        yield client
    finally:
        client.close()


def consume(book, item, out, sender):
    im, box, stamp = item
    detected = clock()
    if box is None:
        book.observe(im)
        return
    prompt, images, note = book.select(im, box)
    assembled = clock()
    folder = packet(prompt, images, out)
    row = {
        "t": stamp,
        "dequeued": detected,
        "assembled": assembled,
        "box": box,
        "review": False,
        "focus": book.focused,
        "local": bool(note),
        "note": note,
        "images": len(images),
        "folder": folder.name,
        "ready": clock(),
        "prompt": prompt,
    }
    if sender:
        row["status"] = sender.send(folder, trace=lambda key: row.setdefault(key, clock()))
        row["done"] = clock()
    return row


@contextmanager
def teardown(stream, out):
    try:
        yield
    finally:
        try:
            for i, s in enumerate(stream.book.sheets):
                s.image.save(out / f"sheet{i}.png")
        finally:
            stream.close()


def run(path, realtime=False, variant="clean", loops=1, web=False):
    cv.setNumThreads(3)
    root = RUNS / "replay"
    root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=root, prefix="timed-" if realtime else "fast-"))
    print(out)
    with path.open("rb") as src:
        digest = hashlib.file_digest(src, "sha256").hexdigest()
    info = {
        "hash": digest,
        "python": platform.python_version(),
        "av": av.__version__,
        "opencv": cv.__version__,
        "processor": platform.processor(),
        "realtime": realtime,
        "variant": variant,
        "web": web,
        "frames": 0,
        "changes": 0,
        "max_queue": 0,
        "peak_rss": 0,
        "dropped": 0,
        "bridges_deferred": 0,
        "max_lag": 0,
        "stress_skipped": 0,
        "events": [],
        "observations": [],
        "slow_observations": [],
        "loops": [],
    }
    stream = Prepared()
    book = stream.book
    process = psutil.Process()
    times = []
    with teardown(stream, out), receiver(web) as page:
        begin = clock()
        for cycle in range(loops):
            events = queue.Queue(maxsize=8)
            stamps = {}
            times.append(stamps)
            errors = []
            cancel = threading.Event()

            def drain(events=events, cycle=cycle, wait=False):
                while True:
                    try:
                        item = events.get(timeout=0.05 if wait else 0)
                    except queue.Empty:
                        return
                    wait = False
                    received = clock()
                    row = consume(stream, item, out, page)
                    if row is None and clock() - received > 1:
                        info["slow_observations"].append([item[2], round(clock() - received, 3)])
                    if row:
                        row["index"] = [s.layout and s.layout.titles for s in book.sheets[-6:]]
                        row["cycle"] = cycle
                        info["events"].append(row)
                    else:
                        info["observations"].append(
                            [round(item[2], 3), len(book.sheets), book.viewport]
                        )

            def produce(events=events, cancel=cancel, stamps=stamps, errors=errors, drain=drain):
                try:
                    laser = Laser()
                    stable = StableFrames(events)
                    base = None
                    origin = clock()
                    for t, pic in decoded_frames(
                        path,
                        variant,
                        info,
                        changes=True,
                        tracking=lambda laser=laser: bool(getattr(laser, "frames", 0)),
                    ):
                        if cancel.is_set():
                            break
                        if realtime:
                            # Keep the source clock fixed. Drain late frames in order.
                            delay = origin + t - clock()
                            if delay > 0:
                                time.sleep(delay)
                        stamps.setdefault(t, clock())
                        if realtime:
                            info["max_lag"] = max(info["max_lag"], clock() - origin - t)
                        info["frames"] += 1
                        stable.flush(t)
                        if pic is None:
                            if not realtime:
                                drain()
                            continue
                        info["size"] = pic.size
                        if info["frames"] % 20 == 1:
                            info["peak_rss"] = max(info["peak_rss"], process.memory_info().rss)
                        thumb = (
                            None
                            if variant == "clean"
                            else cv.resize(
                                np.asarray(pic.convert("L")),
                                (pic.width // 8, pic.height // 8),
                                interpolation=cv.INTER_AREA,
                            ).astype("int16")
                        )
                        stable.flush(t)
                        if (
                            variant == "clean"
                            or getattr(laser, "frames", 0)
                            or base is None
                            or base.shape != thumb.shape
                            or diff_score(thumb, base, 9) >= 0.00015
                        ):
                            base = thumb
                            info["changes"] += 1
                            info["dropped"] += process_frame(laser, stable, events, pic, t)
                        info["max_queue"] = max(info["max_queue"], events.qsize())
                        if not realtime:
                            drain()
                    stable.flush(0, force=True)
                    info["bridges_deferred"] += stable.skipped
                except Exception as e:  # noqa: BLE001 - re-raised in the consumer
                    errors.append(e)

            if realtime:
                worker = threading.Thread(target=produce)
                worker.start()
                try:
                    while worker.is_alive():
                        # Wait for frame delivery, not for the decoder thread to exit.
                        drain(wait=True)
                finally:
                    cancel.set()
                    worker.join()
            else:
                produce()
            if errors:
                raise errors[0]
            drain()
            if not stamps:
                raise ValueError("没有可解码帧")
            info["loops"].append(
                [
                    len(book.sheets),
                    sum(s.cost for s in book.sheets),
                    process.memory_info().rss,
                ]
            )
        info["seconds"] = round(clock() - begin, 3)

    info["after_clear"] = len(book.sheets)

    def save():
        (out / "report.json").write_text(
            json.dumps(info, indent=2, ensure_ascii=False), encoding="utf8"
        )

    save()
    truth = REPLAY / (digest + ".json")
    if (
        truth.exists()
        and (spec := json.loads(truth.read_text(encoding="utf-8-sig")))["sha256"] == digest
    ):
        from verify_replay import evaluate

        info["checks"] = evaluate(path, out, spec, info, times)
        save()
    print(
        "离线回放",
        info["frames"],
        "帧，事件",
        len(info["events"]),
        "，已真发到专用浏览器" if web else "，仅本地",
        "详见 report.json",
    )
    if "checks" not in info:
        print("无匹配标注，未计入验收")
    return out


def regression(path):
    ok = True
    for realtime in (False, True):
        out = run(path, realtime=realtime)
        data = json.loads((out / "report.json").read_text(encoding="utf8"))
        if "checks" not in data:
            raise ValueError("缺少与本视频摘要匹配的 tests/replay/<sha256>.json 标注")
        check = data["checks"][0]
        matches = check["matches"]
        confirmed = data["events"]
        ok &= (
            not any(check[k] for k in ("missed", "duplicate", "false_positive"))
            and not data["dropped"]
            and not data["after_clear"]
            and len(matches) == len(confirmed)
            and all(
                m["complete"] and m["focus"] and (not realtime or m["within_target"]) for m in matches
            )
        )
    return ok

