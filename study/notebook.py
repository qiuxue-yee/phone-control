"""Session-only mosaics. A clean viewport replaces what it covers, including erasures."""

from dataclasses import dataclass

import cv2 as cv
import numpy as np
from PIL import Image


def bands(valid):
    cuts = np.diff(np.r_[False, valid, False].astype("int8"))
    return list(zip(np.flatnonzero(cuts == 1).tolist(), np.flatnonzero(cuts == -1).tolist()))


def panels(frame, gray=None):
    # Exclude Goodnotes chrome, side gutters and horizontal page breaks.
    if gray is None:
        gray = np.asarray(frame.convert("L"))
    # A portrait sheet zoomed to fit a landscape display may occupy only
    # a third of its width. Measure row coverage within that sheet, but only
    # with a unique centred column between dark margins.
    w, h = frame.size
    left, right = 0, w
    min_width = w * 0.52
    landscape = w > h
    if landscape:
        body = gray[h // 4: h * 7 // 8]
        white = (body > 172).mean(axis=0)
        paper = cv.morphologyEx((white > .42).astype("uint8")[None, :], cv.MORPH_CLOSE, np.ones((1, 17), np.uint8))
        spans = [(a, b) for a, b in bands(paper.ravel() > 0) if b - a > w * .12]      # a ruled box's side is paper too
        if len(spans) == 1:
            a, b = spans[0]
            if (.24 * w <= b - a < .60 * w and abs(a + b - w) < .10 * w
                    and white[:a].mean() < .10 and white[b:].mean() < .10):
                left, right = a, b
                min_width = (b - a) * .80
    rows = (gray[:, left:right] > 185).mean(axis=1) > 0.46
    rows = cv.morphologyEx(
        rows.astype("uint8")[:, None], cv.MORPH_CLOSE, np.ones((5, 1), np.uint8)
    ).ravel()
    for top, bottom in bands(rows):
        if bottom - top < 95:
            continue
        columns = (gray[top:bottom] > 172).mean(axis=0) > 0.42
        columns = cv.morphologyEx(
            columns.astype("uint8")[None, :], cv.MORPH_CLOSE, np.ones((1, 17), np.uint8)
        ).ravel()
        spans = [(l, r) for l, r in bands(columns) if r - l > w * .12]
        if len(spans) == 1:
            l, r = spans[0]
            if r - l > min_width and (left == 0 or (abs(l - left) + abs(r - right)) < w * .07):
                yield l, top, r, bottom


def clean_panel(frame, bounds, gray=None):
    """Mask anchored Goodnotes controls, preserving older paper under the mask."""
    l, t, r, b = bounds
    view = frame.crop(bounds)
    w, h = frame.size
    if (
        t < h * 0.10
        or np.mean(np.asarray(frame.crop((0, 0, w, int(0.09 * h))).convert("L")) < 130) < 0.68
    ):
        return view, None
    a = gray if gray is not None else np.asarray(frame.convert("L"))
    mask = np.full((h, w), 255, np.uint8)
    # Floating dark palettes on the top edge and the small lower page counter.
    for left, top, right, bottom in (
        (0.17, 0.142, 0.83, 0.22),
        (0.90, 0.142, 1, 0.22),
        (0, 0.925, 0.07, 0.975),
    ):
        x, y, x2, y2 = (
            round(left * w),
            round(top * h),
            round(right * w),
            round(bottom * h),
        )
        zone = a[y:y2, x:x2]
        dark = zone < 146
        cols = dark.mean(axis=0) > 0.24
        if top < 0.2:
            cols = cv.morphologyEx(
                cols.astype("uint8")[None, :], cv.MORPH_CLOSE, np.ones((1, round(w * 0.057)), np.uint8)
            )[0]
        for start, end in bands(cols):
            if end - start < w * 0.021:
                continue
            if dark[:, start:end].mean() > 0.34:
                mask[max(0, y - 6) : y2 + 12, max(0, x + start - 8) : x + end + 8] = 0
    mask[:, int(0.993 * w) :] = 0
    mask[int(0.975 * h) :, int(0.98 * w) :] = 0
    # Thin overlay scrollbars on the bottom edge.
    for j in range(round(h * 0.981), h):
        if ((a[j] > 178) & (a[j] < 245)).mean() > 0.20:
            mask[j - 1 : j + 2] = 0
    valid = Image.fromarray(mask[t:b, l:r])
    return Image.composite(view, Image.new("RGB", view.size, "white"), valid), valid


def features(image):
    # SIFT builds multiple full pyramids. Bound the transient allocation on
    # tall mosaics without shrinking handwriting or changing page coordinates.
    sift = cv.SIFT_create(nfeatures=1600)
    gray = np.asarray(image.convert("L"))
    h, w = gray.shape
    if h * w <= 1_100_000:
        keys, desc = sift.detectAndCompute(gray, None)
        return np.float32([p.pt for p in keys]), desc
    stride = max(256, (850_000 // w) // 32 * 32)
    candidates = []
    for top in range(0, h, stride):
        offset = max(0, top - 64)
        keys, rows = sift.detectAndCompute(gray[offset:top + stride + 64], None)
        for j, k in enumerate(keys):
            x, y = k.pt
            if top <= y + offset < top + stride:
                candidates.append((k.response, (x, y + offset), rows[j]))
        # Keep only the best 1600 descriptors, independent of scroll length.
        candidates.sort(key=lambda p: -p[0])
        del candidates[1600:]
    return (np.float32([p[1] for p in candidates]),
            np.float32([p[2] for p in candidates]) if candidates else None)


def alignment(source, target):
    xy, desc = source
    uv, bank = target
    if min(len(xy), len(uv)) < 15:
        return None
    pairs = [a for a, b in cv.BFMatcher().knnMatch(desc, bank, k=2) if a.distance < 0.68 * b.distance]
    if len(pairs) < 14:
        return None
    src = xy[[m.queryIdx for m in pairs]]
    dst = uv[[m.trainIdx for m in pairs]]
    matrix, mask = cv.estimateAffinePartial2D(src, dst, ransacReprojThreshold=2.5)
    if matrix is None or abs(matrix[1, 0]) > 0.007 or not 0.32 < matrix[0, 0] < 3:
        return None
    ok = mask.ravel().astype(bool)
    if ok.sum() < 14 or np.ptp(src[ok], axis=0).min() < 40 or np.ptp(src[ok], axis=0).max() < 125:
        return None
    scale = matrix[0, 0]
    if abs(scale - 1) < 0.002:
        scale = 1.0
    dx, dy = np.median(dst[ok] - src[ok] * scale, axis=0)
    return int(ok.sum()), float(scale), round(float(dx)), round(float(dy))


def same_content(view, target, scale, dx, dy):
    # Headers and footers can produce many perfectly aligned keypoints even
    # when the body is a completely different problem. Compare the full overlap.
    w, h = round(view.width * scale), round(view.height * scale)
    l, t, r, b = (
        max(dx, 0),
        max(dy, 0),
        min(dx + w, target.width),
        min(dy + h, target.height),
    )
    if min(r - l, b - t) < 50:
        return False
    before = np.asarray(target.crop((l, t, r, b)).convert("L")) < 155
    source = view.convert("L").resize((w, h))
    after = np.asarray(source.crop((l - dx, t - dy, r - dx, b - dy))) < 155

    def coverage(a, b):
        return (a & (cv.dilate(b.astype("uint8"), np.ones((5, 5), np.uint8)) > 0)).sum() / max(
            1, a.sum()
        )

    return max(coverage(before, after), coverage(after, before)) > 0.75


def vertical_step(previous, view):
    """Use the phone stream's motion estimator on small paper-only luminance planes."""
    from phone_control.motion import shift_between

    if previous.size != view.size:
        return None
    w, h = view.size
    a, b = [np.asarray(im.convert("L")) for im in (previous, view)]
    if (cv.absdiff(a, b) > 25).mean() < 0.002:
        return 0
    if view.height < 240:
        return None
    # shift_between reports twice the displacement in its input arrays.
    planes = [
        cv.resize(gray, (w // 4, h // 4), interpolation=cv.INTER_AREA).astype("float32")
        for gray in (a, b)
    ]
    result = shift_between(*planes, max_shift=planes[0].shape[0] - 24)
    if result["state"] == "unclear":
        return None
    dy = round(result["shift"] * h / (2 * planes[0].shape[0]))
    # Refine to an exact row in the original before appending the exposed strip.
    lo, hi = max(0, -dy) + 5, min(h, h - dy) - 5
    if hi - lo < 90:
        return None
    match = cv.matchTemplate(a[lo + dy - 5 : hi + dy + 5], b[lo:hi], cv.TM_CCOEFF_NORMED)
    step = dy + int(match.argmax()) - 5
    if match.max() < 0.72 or not same_content(view, previous, 1, 0, step):
        return None
    return step


@dataclass(eq=False)
class Sheet:
    image: Image.Image
    features: tuple
    serial: int
    layout: object = None
    pdf: tuple | None = None            # (paper, page, points per pixel, height of the top edge), see prepared.py
    added: int = 0                      # rows of pixels that came on top since it began
    viewport: tuple | None = None
    native: tuple | None = None

    def shift(self, rows):
        """ROWS of pixels were added on top: what lies where on the PDF moves down with the picture."""
        self.added += rows
        if self.pdf:
            paper, page, scale, top = self.pdf
            self.pdf = paper, page, scale, top - rows * scale

    def snapshot(self):
        # OCR is read-only. Copy only on an overlapping in-place update.
        import weakref
        snap = Sheet(self.image, (), self.serial)
        self._reader = weakref.ref(snap)
        return snap

    def writable(self):
        reader = getattr(self, "_reader", None)
        snap = reader() if reader else None
        return self.image.copy() if snap and snap.image is self.image else self.image

    def points(self):
        if not self.features:
            self.features = features(self.image)
        return self.features

    @property
    def cost(self):
        return self.image.width * self.image.height * 3 + sum(
            a.nbytes for a in self.features if a is not None
        )


class Notebook:
    def __init__(self, limit=256 * 1024 * 1024):
        self.limit = limit
        self.sheets = []
        self.visible = []
        self.serial = 0
        self.evicted = 0
        self.current = None
        self.viewport = None
        self.on_evict = None                               # called with a sheet that has to leave the memory

    def clear(self):
        self.visible = []
        self.sheets.clear()
        self.current = None
        self.viewport = None
        self.evicted = 0

    def add(self, view, valid=None):
        self.serial += 1
        if view.width > 1440:
            view = view.resize((1440, round(1440 * view.height / view.width)), Image.Resampling.LANCZOS)
        if valid is not None:
            valid = valid.resize(view.size, Image.Resampling.NEAREST)
        native = view.size
        factor = view.width
        best = []
        # The same viewport can show the end of one paper and the start of the next.
        for recent in reversed(self.sheets[-2:]):
            if not recent.viewport:
                continue
            x, y, w, h = recent.viewport
            if (w, h) != view.size and native != recent.native:
                continue
            previous = recent.image.crop((x, y, x + w, y + h))
            probe = view if view.size == (w, h) else view.resize((w, h))
            step = 0 if previous == probe else vertical_step(previous, probe)
            if step is not None:
                best.append((1, w / view.width, x, y + step, recent))
                break
        if not best:
            points = features(view)
            if len(points[0]) < 15:
                raise ValueError("题面特征太少，请保留文字区域")
            for sheet in reversed(self.sheets):
                match = alignment(points, sheet.points())
                if match and same_content(view, sheet.image, *match[1:]):
                    best.append((*match, sheet))
                    # A dense match on the immediately preceding viewport has
                    # stronger continuity evidence than a repeated remote header.
                    if sheet is self.current and match[0] >= 65:
                        break
            best.sort(key=lambda row: -row[0])
        if best and (len(best) == 1 or best[0][0] > best[1][0] * 1.5):
            _, scale, dx, dy, sheet = best[0]
            w, h = round(view.width * scale), round(view.height * scale)
            x0, y0 = min(0, dx), min(0, dy)
            size = (
                max(sheet.image.width, dx + w) - x0,
                max(sheet.image.height, dy + h) - y0,
            )
            if size[0] > 3600 or size[1] > 12000:
                raise ValueError("连续页面过长，请分段观察")
            canvas = sheet.image
            if size != sheet.image.size:
                canvas = Image.new("RGB", size, "white")
                canvas.paste(sheet.image, (-x0, -y0))
            if (w, h) != view.size:
                view = view.resize((w, h), Image.Resampling.LANCZOS)
            if valid is not None and valid.size != view.size:
                valid = valid.resize(view.size, Image.Resampling.NEAREST)
            pos = (dx - x0, dy - y0)
            old = canvas.crop((*pos, pos[0] + w, pos[1] + h))
            if valid is not None:
                view = Image.composite(view, old, valid)
            # Ignore codec noise in unchanged regions. Retain sharp historical strokes.
            a, b = (np.asarray(pic.convert("L")) for pic in (old, view))
            change = cv.absdiff(a, b) > 30
            if size == sheet.image.size and not change.any():
                self.sheets.remove(sheet)
                self.sheets.append(sheet)
                self.current = sheet
                self.viewport = sheet.viewport = (*pos, w, h)
                return sheet, *pos, w
            if size == sheet.image.size and change.mean() < 0.008:
                canvas = sheet.writable()
                changed = cv.dilate(change.astype("uint8"), np.ones((7, 7), np.uint8))
                canvas.paste(view, pos, Image.fromarray(changed * 255))
            elif (
                (a < 165).sum() > 1500
                and (b < 165).sum() > 1500
                and cv.Laplacian(b, cv.CV_32F).var() < 0.25 * cv.Laplacian(a, cv.CV_32F).var()
            ):
                # Motion blur is only useful for finding the viewport.
                if size != sheet.image.size:
                    canvas.paste(view, pos)
                    canvas.paste(sheet.image, (-x0, -y0))
            else:
                if canvas is sheet.image:
                    canvas = sheet.writable()
                canvas.paste(view, pos)
            self.sheets.remove(sheet)
            if size != sheet.image.size:
                layout = sheet.layout
                sheet.layout = None
                if (
                    layout
                    and max(-x0, -y0, size[0] - sheet.image.width, size[1] - sheet.image.height) <= 12
                ):
                    from dataclasses import replace

                    sheet.layout = replace(
                        layout, lines=[(y - y0, *fields) for y, *fields in layout.lines]
                    )
            sheet.image = canvas
            sheet.features = ()
            sheet.serial = self.serial
            sheet.shift(-y0)
            offset = (dx - x0, dy - y0, w)
        else:
            sheet = Sheet(view, points, self.serial)
            offset = (0, 0, factor)
        sheet.native = native
        self.current = sheet
        self.viewport = sheet.viewport = (*offset, view.height)
        self.sheets.append(sheet)
        while len(self.sheets) > 1 and sum(s.cost for s in self.sheets) > self.limit:
            gone = self.sheets.pop(0)
            self.evicted += 1
            if self.on_evict:
                self.on_evict(gone)
        return sheet, *offset

    def absorb(self, sheet, other, fit, lines=()):
        """Put OTHER, an older picture of the same page, under SHEET. FIT: how it lies there; LINES: its text rows."""
        from dataclasses import replace

        scale, x, y = fit
        w, h = round(other.width * scale), round(other.height * scale)
        width = max(sheet.image.width, x + w) - min(0, x)
        height = max(sheet.image.height, y + h) - min(0, y)
        if width > 3200 or height > 12000:
            return False
        left, top, tall = max(0, -x), max(0, -y), sheet.image.height
        canvas = Image.new("RGB", (width, height), "white")
        canvas.paste(other.resize((w, h), Image.Resampling.LANCZOS), (x + left, y + top))
        canvas.paste(sheet.image, (left, top))
        sheet.image, sheet.features = canvas, ()
        sheet.shift(top)
        if sheet.viewport:
            a, b, *size = sheet.viewport
            sheet.viewport = (a + left, b + top, *size)
            if sheet is self.current:
                self.viewport = sheet.viewport
        self.visible = [(bounds, s, dy + top if s is sheet else dy, view) for bounds, s, dy, view in self.visible]
        if sheet.layout:                                   # the old rows above and below what is on the screen
            old = [(round(r[0] * scale) + y + top, round(r[1] * scale), *r[2:]) for r in lines]
            now = [(r[0] + top, *r[1:]) for r in sheet.layout.lines]
            sheet.layout = replace(sheet.layout, lines=sorted(
                now + [r for r in old if r[0] + r[1] / 2 < top or r[0] + r[1] / 2 > top + tall]))
        return True

    def reconnect(self, current, cy):
        """Bridge older fragments when an intervening view matches more than one.
        Keep the marked viewport at native scale, in front of all older pixels."""
        while len(self.sheets) > 1:
            matches = []
            for other in self.sheets:
                if other is current:
                    continue
                fit = alignment(other.points(), current.points())
                if not fit or fit[0] < 22:
                    continue
                count, scale, x, y = fit
                w, h = (
                    round(other.image.width * scale),
                    round(other.image.height * scale),
                )
                width = max(current.image.width, x + w) - min(0, x)
                height = max(current.image.height, y + h) - min(0, y)
                if (
                    width > 3200
                    or height > 12000
                    or not same_content(other.image, current.image, scale, x, y)
                ):
                    continue
                matches.append((count, other, scale, x, y, w, h, width, height))
            if not matches:
                break
            _, other, _, x, y, w, h, width, height = max(matches, key=lambda m: m[0])
            self.sheets.remove(other)
            if width == current.image.width and height == current.image.height:
                continue
            left, top = max(0, -x), max(0, -y)
            canvas = Image.new("RGB", (width, height), "white")
            canvas.paste(
                other.image.resize((w, h), Image.Resampling.LANCZOS),
                (x + left, y + top),
            )
            canvas.paste(current.image, (left, top))
            current.image = canvas
            current.features = ()
            self.viewport = current.viewport = None
            current.layout = current.pdf = None
            cy += top
        return cy

    def observe(self, frame, box=None):
        selected = None
        self.visible = []
        gray = np.asarray(frame.convert("L"))
        for bounds in panels(frame, gray):
            l, t, r, b = bounds
            has_mark = box and l <= (box[0] + box[2]) / 2 < r and t <= (box[1] + box[3]) / 2 < b
            try:
                sheet, _dx, dy, width = self.add(*clean_panel(frame, bounds, gray))
                self.visible.append((bounds, sheet, dy, width))
            except ValueError:
                if has_mark:
                    raise
                continue
            if has_mark:
                scale = width / (r - l)
                selected = sheet, dy + ((box[1] + box[3]) / 2 - t) * scale
        if box and not selected:
            raise ValueError("请在白色纸面内标记，保留当前题目")
        return selected
