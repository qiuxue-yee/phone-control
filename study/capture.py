"""RGB frames in memory. Only a completed, faded circle produces a selection."""

import cv2 as cv
import numpy as np
from PIL import ImageDraw

from paper import render


def red(rgb):
    r, g, b = cv.split(np.asarray(rgb))
    excess = cv.subtract(r, cv.max(g, b))
    return cv.inRange(excess, 85, 255) & cv.inRange(r, 165, 255)


def bright_core(image, edges):
    # Goodnotes draws two saturated rails with a narrow white-hot gap.
    # Closing bridges the rails. Sample only newly bridged light pixels.
    kernel = cv.getStructuringElement(cv.MORPH_ELLIPSE, (9, 9))
    bridge = cv.morphologyEx(edges, cv.MORPH_CLOSE, kernel) & ~edges
    return bridge & cv.inRange(np.asarray(image), (225, 176, 176), (255, 255, 255))


def rings(mask, core):
    contours, _ = cv.findContours(
        cv.morphologyEx(mask, cv.MORPH_CLOSE, np.ones((15, 15), np.uint8)),
        cv.RETR_EXTERNAL,
        cv.CHAIN_APPROX_SIMPLE,
    )
    boxes = []
    for c in contours:
        x, y, w, h = cv.boundingRect(c)
        if min(w, h) < 22 or not 0.18 < w / h < 7:
            continue
        patch = mask[y : y + h, x : x + w]
        count = cv.countNonZero(patch)
        hot = cv.countNonZero(core[y : y + h, x : x + w])
        if hot < 0.055 * count:
            continue
        if cv.contourArea(c) < 0.48 * w * h or count > 0.57 * w * h:
            # A small, thick trace can have a narrow gap or a heavy start dot.
            # Require the white core around the loop and a clear central hole.
            if min(w, h) < 30 or hot < 0.13 * count or count > 0.69 * w * h:
                continue
            center = patch[2 * h // 5 : 3 * h // 5, 2 * w // 5 : 3 * w // 5]
            if cv.countNonZero(center) > center.size * 0.15:
                continue
            yy, xx = np.nonzero(core[y : y + h, x : x + w])
            angles = np.arctan2(yy / h - 0.5, xx / w - 0.5)
            if np.count_nonzero(np.histogram(angles, 16, (-np.pi, np.pi))[0]) < 14:
                continue
        boxes.append((x, y, x + w, y + h))
    return boxes


def ring(mask, core):
    boxes = rings(mask, core)
    return boxes[0] if len(boxes) == 1 else None


def loose_box(trail, core, scale):
    """One compact laser stroke with a white core that did not fully close: still counts as a circle."""
    joined = cv.dilate(trail, cv.getStructuringElement(cv.MORPH_ELLIPSE, (5, 5)))
    _, _, stats, _ = cv.connectedComponentsWithStats(joined)
    boxes = []
    for x, y, w, h, _ in stats[1:]:
        if not 27 <= min(w, h) <= max(w, h) < 140:
            continue
        roi = np.s_[y : y + h, x : x + w]
        if cv.countNonZero(core[roi]) > 80 and cv.countNonZero(trail[roi]) > 400:
            boxes.append(tuple(int(scale * v) for v in (x, y, x + w, y + h)))
    return boxes[0] if len(boxes) == 1 else None


class Laser:
    def __init__(self):
        self.base = None
        self.review = None
        self.last = -10

    def reset(self, image, r, gray, geometry):
        self.base, self.old, self.gray, self.geometry = image, r, gray, geometry
        # Before the first stroke there is no accumulated trail. Reuse the
        # empty masks across ordinary writing, never across a tracked stroke.
        if getattr(self, "frames", None) != 0 or self.trail.shape != r.shape:
            self.trail = np.zeros_like(r)
            self.core = np.zeros_like(r)
        self.start = None
        self.boxes = []
        self.soft = cv.dilate(self.strength, np.ones((3, 3), np.uint8))
        self.frames = 0
        self.travel = False
        self.closed = None

    def feed(self, image, stamp, geometry=0):
        hits = self.feed_all(image, stamp, geometry)
        return hits[0] if len(hits) == 1 else None

    def feed_all(self, image, stamp, geometry=0):
        # The USB stream can be 2360 x 1640. Keep the clean frame at full resolution.
        self.reason = None
        self.review = None
        scale = max(1, (image.width + 1599) // 1600)
        rgb = np.asarray(image.reduce(scale) if scale > 1 else image)
        rr, g, b = cv.split(rgb)
        self.strength = cv.subtract(rr, cv.max(g, b))
        r = cv.inRange(self.strength, 85, 255) & cv.inRange(rr, 165, 255)
        gray = cv.cvtColor(rgb, cv.COLOR_RGB2GRAY)
        if self.base is None or self.geometry != geometry or self.base.size != image.size:
            self.reset(image, r, gray, geometry)
            return []
        # Compression pulses around red handwriting can repeatedly cross the red
        # threshold. Require a real increase in chroma, relative to nearby pixels.
        new = r & cv.inRange(cv.subtract(self.strength, self.soft), 46, 255)
        count = cv.countNonZero(new)
        if not self.frames and count <= 20:
            # Neither motion branch can produce a selection or a review here.
            self.reset(image, r, gray, geometry)
            return []
        away = cv.dilate(new, np.ones((17, 17), np.uint8)) == 0
        change = (cv.absdiff(gray, self.gray) > 38) & away
        lost = (self.old & ~cv.dilate(r, None)) > 0
        moving = change.mean() > 0.006 or (lost & away).sum() > 120
        result = []
        # A completed loop may move vertically with the page during fade.
        # Keep the original clean view and position. Never follow a changed geometry.
        if (moving or self.travel) and self.closed and stamp - self.start < 4:
            self.travel = True
            # Look for the fading rails throughout the column, independent of scroll.
            l, t, right, bottom = self.closed
            band = cv.subtract(self.strength, self.soft)[
                min(t, gray.shape[0] // 7) :, max(l - 4, 0) : right + 4
            ]
            faded = cv.countNonZero(cv.inRange(band, 34, 255)) < max(35, (right - l) * 0.9)
            if not faded or stamp - self.start < 0.12:
                return []
            if stamp - self.last > 0.65 and stamp - self.start >= 0.06:
                result = [(self.base, tuple(v * scale for v in self.closed))]
                self.last = stamp
            self.reason = "scroll_fade" if result else "cooldown"
            self.reset(image, r, gray, geometry)
            return result
        if not moving and (self.start is None or stamp - self.start < 4):
            if count > (80 if self.frames else 20):
                if self.start is None:
                    self.start = stamp
                # Closing with a 9x9 kernel has an eight-pixel dependency
                # radius. Keep that halo and update only the affected area.
                x, y, width, height = cv.boundingRect(new)
                region = np.s_[max(0, y - 8):y + height + 8, max(0, x - 8):x + width + 8]
                self.core[region] |= bright_core(rgb[region], new[region])
                self.trail |= new
                self.frames += 1
                # Track each closed loop before later strokes join it. Only
                # release it once the trail disappears from the same scene.
                for box in rings(self.trail, self.core):
                    l, t, rgt, bottom = box
                    roi = np.s_[t:bottom, l:rgt]
                    if cv.countNonZero(self.trail[roi]) < max(130, 0.85 * (rgt - l + bottom - t)):
                        continue
                    for i, (x1, y1, x2, y2) in enumerate(self.boxes):
                        if (
                            x2 > l
                            and y2 > t
                            and x1 < rgt
                            and y1 < bottom
                            and not self.travel
                            and max(rgt - l, bottom - t) <= max(x2 - x1, y2 - y1) * 2
                        ):
                            self.boxes[i] = box
                    if not any(
                        x2 > l and y2 > t and x1 < rgt and y1 < bottom for x1, y1, x2, y2 in self.boxes
                    ):
                        self.boxes.append(box)
                if len(self.boxes) == 1:
                    bounds = cv.boundingRect(self.trail)
                    x, y, w, h = bounds
                    region = self.trail[y : y + h, x : x + w]
                    if (
                        min(w, h) >= 27
                        and 0.45 < w / h < 2.25
                        and max(w, h) < min(r.shape) * 0.22
                        and cv.countNonZero(self.core) > 0.065 * cv.countNonZero(region)
                    ):
                        hole = region[2 * h // 5 : 3 * h // 5, 2 * w // 5 : 3 * w // 5]
                        if cv.countNonZero(hole) < hole.size * 0.18:
                            yy, xx = np.nonzero(region)
                            angles = np.arctan2(yy / h - 0.5, xx / w - 0.5)
                            if np.count_nonzero(np.histogram(angles, 16, (-np.pi, np.pi))[0]) >= 15:
                                self.closed = (x, y, x + w, y + h)
                                self.boxes = [self.closed]
                return []
            if (
                self.boxes
                and cv.countNonZero(
                    self.trail & cv.inRange(cv.subtract(self.strength, self.soft), 10, 255)
                )
                > 90
            ):
                return []
            if (
                self.boxes
                and self.frames
                and stamp - self.last > 0.65
                and 0.06 <= stamp - self.start < 4
            ):
                self.last = stamp
                result = [(self.base, tuple(v * scale for v in box)) for box in self.boxes]
        loose = False
        if not result and self.frames >= 3 and stamp - self.last > 0.65 and stamp - self.start < 4:
            # A compact laser stroke with the white core that did not quite close: send it anyway.
            candidate = loose_box(self.trail, self.core, scale)
            if candidate:
                result = [(self.base, candidate)]
                self.last = stamp
                loose = True
        if self.frames:
            self.reason = ("loose" if loose else "accepted" if result else "motion" if moving
                           else "timeout" if stamp - self.start >= 4 else "open_shape" if not self.boxes
                           else "cooldown" if stamp - self.last <= .65 else "short")
        self.reset(image, r, gray, geometry)
        return result


class PageNotMatched(ValueError):
    """No confident PDF alignment. Only a local worksheet preview is safe."""


def small_mark(box, size):
    l, t, r, b = box
    return max(r - l, b - t) <= 0.14 * min(size)


def sift_points(image):
    keys, descriptors = cv.SIFT_create(nfeatures=1900).detectAndCompute(np.asarray(image.convert("L")), None)
    return np.float32([k.pt for k in keys]), descriptors


class Locator:
    """Lays a view of a printed page onto its PDF. Each page is drawn and read when it is first needed, a fifth of a
    second each; SAVED is an .npz file with that done (see save)."""

    def __init__(self, doc, pages=None, saved=None):
        self.doc = doc
        self.saved = np.load(saved) if saved else {}
        self.pages = sorted(pages) if pages else list(range(1, len(doc) + 1))
        self.banks = {}

    def bank(self, n):
        if n not in self.banks:
            if f"d{n}" in self.saved:
                self.banks[n] = self.saved[f"p{n}"], self.saved[f"d{n}"].astype(np.float32)
            else:
                self.banks[n] = sift_points(render(self.doc[n - 1], 1.5))
        return self.banks[n]

    def save(self, file):
        """Every page's points into FILE. SIFT's numbers are whole and below 256: one byte each."""
        rows = {n: self.bank(n) for n in self.pages}
        np.savez(file, **{f"p{n}": p for n, (p, d) in rows.items() if d is not None},
                 **{f"d{n}": d.astype(np.uint8) for n, (p, d) in rows.items() if d is not None})

    def shortlist(self, points, pages, keep=6):
        """The pages most of the view's points look like, by a third of the points: quick, for a thick notebook."""
        src, desc = points
        if len(pages) <= keep or len(src) < 24:
            return pages
        some = desc[::max(1, len(desc) // 500)]
        alike = {}
        for n in pages:
            bank = self.bank(n)[1]
            if bank is not None and len(bank) > 1:
                alike[n] = sum(m.distance < .7 * s.distance for m, s in cv.BFMatcher().knnMatch(some, bank, k=2))
        return sorted(alike, key=lambda n: -alike[n])[:keep]

    def fits(self, points, among=None):
        """[(matching points, page, transform from pixels of the view to PDF points)], best first."""
        src, desc = points
        hits = []
        if len(src) < 24:
            return hits
        for n in self.pages if among is None else among:
            pts, bank = self.bank(n)
            if bank is None or len(bank) < 2:
                continue
            matches = [
                m for m, s in cv.BFMatcher().knnMatch(desc, bank, k=2) if m.distance < 0.70 * s.distance
            ]
            # one point of the page answers one point of the view: else a letter that comes back everywhere wins
            best = {}
            for m in matches:
                if m.trainIdx not in best or m.distance < best[m.trainIdx].distance:
                    best[m.trainIdx] = m
            matches = list(best.values())
            if len(matches) < 14:
                continue
            xy = src[[m.queryIdx for m in matches]]
            uv = pts[[m.trainIdx for m in matches]] / 1.5
            mat, ok = cv.estimateAffinePartial2D(xy, uv, ransacReprojThreshold=1.8)
            if mat is None or mat[0, 0] <= 0 or abs(mat[1, 0]) > 0.025 * mat[0, 0]:
                continue
            good = uv[ok.ravel() == 1]
            wide, tall = np.ptp(good, axis=0) if len(good) else (0, 0)
            # points all over the view, or many along one line of print (the rest is handwriting)
            if len(good) < 14 or min(wide, tall) < 35 and not (len(good) >= 40 and wide > 150):
                continue
            hits.append((len(good), n, mat))
        return sorted(hits, key=lambda h: -h[0])

    def align(self, im, among=None):
        """The one page IM shows (among AMONG when given) and the transform; PageNotMatched when that is not clear."""
        hits = self.fits(sift_points(im), among)
        if not hits or (len(hits) > 1 and hits[0][0] < 1.6 * hits[1][0]):
            raise PageNotMatched("无法唯一对齐原卷")
        return hits[0][1:]


def screen(image, box, bounds=None):
    """The page as it is on the screen now, with the circled spot framed."""
    left, top, right, bottom = bounds or (0, 0, *image.size)
    view = image.crop((left, top, right, bottom))
    ImageDraw.Draw(view).rectangle((box[0] - left, box[1] - top, box[2] - left, box[3] - top), outline="#227cb3", width=4)
    return view
