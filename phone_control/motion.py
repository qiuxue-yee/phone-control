"""Did the content under the finger really scroll? Judged from pictures only, for any app.

    from phone_control.motion import scroll_shift
    start = ipad.wait_still()
    a = ipad.scroll("down", at=(x, y), observe=area)
    end = ipad.wait_still()
    r = scroll_shift(start, end, area, during=a.after)
    r["state"]   # moved / bounced / still / unclear

Method: small textured patches of the area in the first picture (blank patches are skipped), each matched
vertically in the later picture (luma at half resolution); the median shift of the patches that match well, and
how many of the moving ones agree on the direction. Patches that stay put while the rest moves are a fixed bar or
an empty column and do not count against a movement. `bounced`: the picture during the gesture had moved, the end
is back where it started (an edge of the list). `unclear`: too few textured patches, or no agreement: do not
conclude that the gesture failed, and do not swipe again blindly.
"""
from __future__ import annotations

from typing import Optional

from .frame import Box, Frame

PATCH = 24          # patch size in half-resolution luma pixels (48 screen pixels)
MIN_STD = 6.0       # grey-level spread below which a patch is blank
GOOD = 6.0          # mean absolute difference (grey levels) of an acceptable match


def _plane(f: Frame, area: Box):
    import numpy as np
    l, t, r, b = f.check_box(area)
    return f.luma(area, block=2).astype(np.float32)


def _match(a, b, max_shift: int):
    """For each textured patch of A: (best vertical shift into B, its mean abs difference)."""
    import numpy as np
    h, w = a.shape
    out = []
    for y in range(0, h - PATCH + 1, PATCH // 2):
        for x in range(0, w - PATCH + 1, PATCH):
            p = a[y:y + PATCH, x:x + PATCH]
            if p.std() < MIN_STD:
                continue
            lo, hi = max(-y, -max_shift), min(h - PATCH - y, max_shift)
            if hi < lo:
                continue
            col = b[y + lo:y + hi + PATCH, x:x + PATCH]
            # every candidate position at once: sliding windows over the column
            win = np.lib.stride_tricks.sliding_window_view(col, (PATCH, PATCH))[:, 0]
            sad = np.abs(win - p).mean(axis=(1, 2))
            k = int(sad.argmin())
            out.append((lo + k, float(sad[k]), y))
    return out


def shift_between(a_img, b_img, max_shift: Optional[int] = None) -> dict:
    """Vertical content shift from luma array A to B (half-resolution pixels; positive = content moved up,
    i.e. scrolled 'down')."""
    import numpy as np
    h = a_img.shape[0]
    max_shift = max_shift or h // 2
    m = _match(a_img, b_img, max_shift)
    good = [(s, d) for s, d, _ in m if d <= GOOD]
    out = {"patches": len(m), "matched": len(good)}
    if len(good) < 3:
        out.update(state="unclear", shift=None, why="too few textured patches match")
        return out
    shifts = np.array([-s for s, _ in good])          # B row y+s holds A's row y: content moved by -s
    moving = shifts[np.abs(shifts) >= 2]
    if len(moving) < max(2, 0.25 * len(good)):
        out.update(state="still", shift=0, agree=1.0)
        return out
    sign = np.sign(np.median(moving))
    agree = float((np.sign(moving) == sign).mean())
    med = float(np.median(moving))
    out.update(shift=round(med * 2), agree=round(agree, 2), moving=int(len(moving)))   # screen pixels
    out["state"] = "moved" if agree >= 0.7 else "unclear"
    if out["state"] == "unclear":
        out["why"] = "the moving patches disagree on the direction"
    return out


def scroll_shift(before: Frame, after: Frame, area: Box, during: Optional[Frame] = None) -> dict:
    """moved / bounced / still / unclear for AREA between BEFORE (still, before the gesture) and AFTER (still,
    after it); DURING (optional, e.g. Action.after) tells a bounce back from no movement at all."""
    if before.size != after.size or before.rotation != after.rotation:
        return {"state": "unclear", "why": "the screen turned", "shift": None}
    a, b = _plane(before, area), _plane(after, area)
    end = shift_between(a, b)
    out = {"state": end["state"], "shift": end.get("shift"), "agree": end.get("agree"),
           "patches": end["patches"], "matched": end["matched"]}
    if end.get("why"):
        out["why"] = end["why"]
    if during is not None and during.size == before.size and end["state"] in ("still", "unclear"):
        mid = shift_between(a, _plane(during, area))
        out["during"] = {"state": mid["state"], "shift": mid.get("shift")}
        if mid["state"] == "moved" and end["state"] == "still":
            out["state"] = "bounced"
    return out
