"""Post-run only. Match manually chosen patches at multiple zooms, with evidence pairs."""

import math

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw


def match(needle, haystacks):
    best = 0.0
    patch = Image.new("RGB", needle.size, "white")
    a = np.asarray(needle.convert("L"))
    for pic, small in haystacks:
        for scale in np.arange(0.5, 1.401, 0.025):
            w, h = [round(x * scale / 3) for x in needle.size]
            if min(w, h) < 4 or h > small.shape[0] or w > small.shape[1]:
                continue
            b = cv.resize(a, (w, h), interpolation=cv.INTER_AREA)
            _, score, _, (x, y) = cv.minMaxLoc(cv.matchTemplate(small, b, cv.TM_CCOEFF_NORMED))
            if score > best:
                best = score
                patch = pic.crop((x * 3, y * 3, (x + w) * 3, (y + h) * 3)).resize(needle.size)
    return round(best, 3), patch


def compare(out, row, spec, refs, name):
    haystacks = []
    if row:
        for f in (out / row["folder"]).glob("study*.png"):
            pic = Image.open(f).convert("RGB")
            haystacks.append((pic, np.asarray(pic.reduce(3).convert("L"))))
    scores = {}
    pending = []
    y = 0
    pairs = []
    for key in [*spec["regions"], *spec["removed"]]:
        ref = refs[key]
        score, found = match(ref, haystacks)
        scores[key] = score
        removed = key in spec["removed"]
        if score >= 0.52 if removed else score < 0.61:
            pending.append(key)
        pairs.append((y, key, ref, found, removed))
        y += ref.height + 27
    board = Image.new("RGB", (1820, y), "white")
    draw = ImageDraw.Draw(board)
    for top, key, ref, found, removed in pairs:
        draw.text(
            (0, top),
            f"{key}  {'should be absent' if removed else 'required'}   NCC {scores[key]}",
            fill="red" if key in pending else "black",
            font_size=17,
        )
        board.paste(ref, (0, top + 24))
        board.paste(found, (910, top + 24))
    board.save(out / f"compare-{name}.png")
    return scores, pending


def evaluate(path, out, truth, info, times):
    from video_replay import decode

    specs = truth["events"]
    refs = [{} for _ in specs]
    wanted = {r[0] for spec in specs for r in [*spec["regions"].values(), *spec["removed"].values()]}
    for t, pic in decode(path, wanted=wanted):
        for spec, images in zip(specs, refs):
            for key, (stamp, *box) in {**spec["regions"], **spec["removed"]}.items():
                if key not in images and t >= stamp - 1e-6:
                    images[key] = pic.crop(box)
    results = []
    for cycle, stamps in enumerate(times):
        rows = [r for r in info["events"] if r["cycle"] == cycle]
        check = {
            "missed": 0,
            "duplicate": 0,
            "false_positive": 0,
            "reviews": sum(r["review"] for r in rows),
            "negative_seconds": sum(b - a for a, b in truth["negative"]),
            "matches": [],
        }
        used = set()
        for i, spec in enumerate(specs):
            candidates = []
            for j, row in enumerate(rows):
                x, y, r, b = row["box"]
                if (
                    not row["review"]
                    and spec["start"] <= row["t"] <= spec["gone"] + 0.65
                    and math.dist(spec["xy"], ((x + r) / 2, (y + b) / 2)) <= spec["radius"]
                ):
                    candidates.append(j)
            available = [j for j in candidates if j not in used]
            row = rows[available[0]] if available else None
            if row:
                used.add(available[0])
            else:
                check["missed"] += 1
            scores, pending = compare(out, row, spec, refs[i], f"{cycle}-{i}")
            ms = None
            # sent: until the images are attached; local only (nothing is sent): until the packet is ready
            done_at = row and (row.get("attach") or (None if "status" in row else row.get("ready")))
            if done_at and info["realtime"] and stamps:
                t0 = next(
                    (wall for t, wall in stamps.items() if t >= spec["gone"] - 1e-6),
                    None,
                )
                if t0 is not None:
                    ms = round((done_at - t0) * 1000, 1)
            check["matches"].append(
                {
                    "expected": spec["label"],
                    "gone": spec["gone"],
                    "actual": row and row["t"],
                    "scores": scores,
                    "review_regions": pending,
                    "focus": bool(
                        row and f"第 {spec['label']} 题" in row["prompt"] and row.get("focus")
                    ),
                    "complete": bool(row and not pending and f"第 {spec['label']} 题" in row["prompt"]),
                    "attach_ms": ms,
                    "within_target": ms is not None and 0 <= ms <= 500,
                }
            )
        for j, row in enumerate(rows):
            if j not in used and not row["review"]:
                dup = any(
                    abs(row["t"] - rows[k]["t"]) < 0.7 and math.dist(row["box"], rows[k]["box"]) < 90
                    for k in used
                )
                check["duplicate" if dup else "false_positive"] += 1
        results.append(check)
    return results
