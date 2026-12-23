"""Reading the screen: settle, picture, OCR text, grid screenshot."""
from __future__ import annotations

from .base import *  # noqa: F401,F403

NEAR_X, NEAR_Y = 0.10, 0.05          # the area round a tap that must still look like the last `shot`
NEAR_SHARE, PAGE_SHARE = 0.08, 0.25  # refuse when this much of that area / of the whole screen changed


def moved_message(diff, changed: int, x: Optional[float] = None, y: Optional[float] = None) -> Optional[str]:
    """DIFF: the thumbnail's changed points (bool array) since the last `shot`. Without X, Y any change above a
    clock tick counts (a scrolled dark list changes only ~1.5 %, a clock tick ~0.1 %). With X, Y: the area round
    the spot, or a whole new page. None = safe to tap."""
    size = diff.size
    if x is None or y is None:
        bad = changed > size * 0.004
    else:
        h, w = diff.shape
        x1, x2 = max(0, int((x - NEAR_X) * w)), min(w, int((x + NEAR_X) * w) + 1)
        y1, y2 = max(0, int((y - NEAR_Y) * h)), min(h, int((y + NEAR_Y) * h) + 1)
        near = diff[y1:y2, x1:x2]
        bad = near.size > 0 and int(near.sum()) > NEAR_SHARE * near.size or changed > PAGE_SHARE * size
    if bad:
        return (f"the screen changed since your last `shot` ({changed} of {size} points differ"
                + ("" if x is None else ", around the spot too") + "): take a new `shot` and read the coordinates again")
    return None


def edge_ticks(img, box=(0, 0, 1, 1)) -> None:
    """Short red marks on all four edges, labelled on the top and left, in whole-screen fractions: every 0.1 of
    the screen, or for a zoom (BOX = the part shown) every 0.05 / 0.01."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    W, H = img.size
    x1, y1, x2, y2 = box
    step = 0.1 if (x2 - x1, y2 - y1) == (1, 1) else (0.01 if max(x2 - x1, y2 - y1) <= 0.25 else 0.05)
    L = max(10, round(min(W, H) * 0.025))
    for axis, (a, b) in enumerate(((x1, x2), (y1, y2))):
        v = (int(round(a / step, 6)) + 1) * step
        while v < b - 1e-9:
            p = (v - a) / (b - a) * (W if axis == 0 else H)
            label = f"{v:.2f}".rstrip("0").rstrip(".")
            if axis == 0:
                d.line([(p, 0), (p, L)], fill=(255, 0, 0), width=2)
                d.line([(p, H - L), (p, H)], fill=(255, 0, 0), width=2)
                d.text((p + 2, L - 2), label, fill=(255, 0, 0))
            else:
                d.line([(0, p), (L, p)], fill=(255, 0, 0), width=2)
                d.line([(W - L, p), (W, p)], fill=(255, 0, 0), width=2)
                d.text((L + 2, p + 1), label, fill=(255, 0, 0))
            v += step


class EyesMixin:
    # ---- eyes --------------------------------------------------------------
    async def wait_still(self, still: float = 0.35, timeout: float = 4.0) -> float:
        """Return once the screen has not changed for STILL seconds (or TIMEOUT). Seconds waited.
        The shared phone_control.still.wait_still on the live stream; screenshots only: a fixed 0.8 s."""
        if not self.frames:
            await asyncio.sleep(0.8)
            return 0.8
        from ..still import wait_still
        from ..stream import FrameTimeout
        t0 = time.monotonic()
        try:
            await asyncio.to_thread(wait_still, self.frames.stream, None, still, timeout, 0.002, self.frames.busy_until)
        except FrameTimeout:
            pass
        return time.monotonic() - t0

    async def settled(self, gap: float = 0.5, tries: int = 5) -> None:
        """Wait until the screen has really stopped: still, and the same again GAP s later. A list coasting to a
        stop changes too little from frame to frame for wait_still alone (12-20: three taps refused because the
        screen went on moving after the agent's `shot --still`)."""
        import numpy as np
        await self.wait_still()
        for _ in range(tries):
            a = await self._thumb()
            await asyncio.sleep(gap)
            b = await self._thumb()
            if int((np.abs(a - b) > 18).sum()) <= a.size * 0.004:
                return
            await self.wait_still()

    async def image(self):
        """Current screen as a PIL image in the orientation you see. From the live stream: the frame carries its
        rotation, so no orientation query is needed (2026-12-17: 78 -> ~15 ms)."""
        from PIL import Image
        f = self.frames.frame() if self.frames else None
        if f is not None:
            self.orientation = _ROT_NAME.get(self.frames.stream.rotation, self.orientation)
            self.native_size = tuple(f.display)
            return f.image()
        await self.refresh_orientation()
        if True:
            from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
            async with ScreenCaptureService(self.rsd) as svc:
                png = (await svc.capture_screenshot())["image"]
            img = Image.open(io.BytesIO(png))
            # screenshots come in the visible orientation; remember the native size for frame cropping
            self.native_size = img.size if self.orientation in ("rot0", "rot180") else (img.size[1], img.size[0])
            return img

    async def look(self, region: Optional[tuple[float, float, float, float]] = None, wait: bool = True,
                   zoom: float = 1) -> list[dict]:
        """Wait for the screen to settle, then OCR it. REGION = (x1, y1, x2, y2) fractions to read only part.
        ZOOM > 1 enlarges the region first: short labels like '_测试' are often missed at normal size."""
        if wait:
            await self.wait_still()
        if not self.native_size[0]:
            await self.image()                     # one screenshot to learn the panel size
        img = await self.image()
        if region:
            x1, y1, x2, y2 = region
            W, H = img.size
            crop = img.crop((int(x1 * W), int(y1 * H), int(x2 * W), int(y2 * H)))
            if zoom > 1:
                from PIL import Image
                crop = crop.resize((int(crop.width * zoom), int(crop.height * zoom)), Image.LANCZOS)
            items = await asyncio.to_thread((await self.get_ocr()).read, crop)
            for it in items:   # back to full-screen fractions
                it["x"] = round(x1 + it["x"] * (x2 - x1), 4); it["y"] = round(y1 + it["y"] * (y2 - y1), 4)
                it["w"] = round(it["w"] * (x2 - x1), 4); it["h"] = round(it["h"] * (y2 - y1), 4)
        else:
            items = await asyncio.to_thread((await self.get_ocr()).read, img)
        self.last_items = items
        return items

    async def shot(self, grid: bool = True, keep: bool = False, still: bool = False,
                   region: Optional[tuple[float, float, float, float]] = None, ticks: bool = False) -> str:
        """Save the screen (with a labelled 10x10 grid) for the AI to view when text is not enough.
        Overwrites logs/shot.png (another device: shot-<its stream port>.png) each time; KEEP saves a dated copy in logs/shots/ (old ones are cleaned after 7 days).
        STILL: wait for the screen to settle first. REGION = (x1, y1, x2, y2): only that part, enlarged, with grid
        lines every 0.01 or 0.05 labelled in whole-screen fractions (a zoom: positions read off it tap as they are).
        TICKS: short marks on the four edges instead of lines across the picture (the agent's view: lines across
        hide what is under them and read no better, 12-20 test)."""
        from PIL import ImageDraw
        if still:
            await self.settled()
        img = (await self.image()).convert("RGB")
        if region:
            x1, y1, x2, y2 = region
            W, H = img.size
            img = img.crop((int(x1 * W), int(y1 * H), max(int(x2 * W), int(x1 * W) + 1), max(int(y2 * H), int(y1 * H) + 1)))
            s = 1400 / max(img.size)
            img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))))
        else:
            img.thumbnail((1400, 1400))
        if grid and ticks:
            edge_ticks(img, region or (0, 0, 1, 1))
        elif grid:
            d = ImageDraw.Draw(img)
            W, H = img.size
            if region:
                step = 0.01 if max(x2 - x1, y2 - y1) <= 0.25 else 0.05
                for axis, (a, b) in enumerate(((x1, x2), (y1, y2))):
                    v = (int(a / step) + 1) * step
                    while v < b - 1e-9:
                        p = (v - a) / (b - a) * (W if axis == 0 else H)
                        line = [(p, 0), (p, H)] if axis == 0 else [(0, p), (W, p)]
                        d.line(line, fill=(255, 0, 0), width=1)
                        d.text((p + 2, 2) if axis == 0 else (2, p + 2), f"{v:.2f}", fill=(255, 0, 0))
                        v += step
            else:
                for i in range(1, 10):
                    d.line([(W * i / 10, 0), (W * i / 10, H)], fill=(255, 0, 0), width=1)
                    d.line([(0, H * i / 10), (W, H * i / 10)], fill=(255, 0, 0), width=1)
                    d.text((W * i / 10 + 2, 2), f"{i/10:.1f}", fill=(255, 0, 0))
                    d.text((2, H * i / 10 + 2), f"{i/10:.1f}", fill=(255, 0, 0))
        if keep:
            (LOG_DIR / "shots").mkdir(exist_ok=True)
            path = LOG_DIR / "shots" / f"shot_{time.strftime('%Y%m%d_%H%M%S')}.png"
        else:
            # the first device keeps logs/shot.png; another one writes its own (shot-8776.png): two services at once
            port = getattr(self, "stream_port", 8766)
            path = LOG_DIR / (("zoom" if region else "shot") + ("" if port == 8766 else f"-{port}") + ".png")
        img.save(path)
        self.shot_thumb = await self._thumb()        # coordinate taps check the screen still looks like this
        return str(path)

    async def screen_moved_since_shot(self, x: Optional[float] = None, y: Optional[float] = None) -> Optional[str]:
        """Coordinates come from the last `shot`. If the screen changed since then (a list scrolled, a page
        opened), they point at something else: say so instead of tapping. With X, Y only the area round that spot
        counts (plus a whole new page): ticking one photo in a grid does not stop the next tap elsewhere."""
        import numpy as np
        if getattr(self, "shot_thumb", None) is None:
            return None
        diff = np.abs(await self._thumb() - self.shot_thumb) > 18
        changed = int(diff.sum())
        return moved_message(diff, changed, x, y)

    @staticmethod
    def _sq(s: str) -> str:
        """Compare form: no spaces, lower case, and OCR look-alikes merged (I/l/1/|, O/0)."""
        import unicodedata
        s = unicodedata.normalize("NFKC", re.sub(r"\s+", "", s)).lower()     # full-width ． ： → . :
        # OCR look-alikes: I/l/1/|, O/0, J read as 」, and underscores / dashes read as 一 — －
        return s.translate(str.maketrans({"i": "l", "1": "l", "|": "l", "0": "o", "_": "-", "一": "-", "—": "-",
                                          "－": "-", "–": "-", "」": "j"}))

    def find(self, text: str, exact: bool = False, fuzzy: bool = True) -> list[dict]:
        """Lines matching TEXT: exact line first, then lines containing it, then (FUZZY) near-misses
        such as one OCR-dropped character ('于本机' for '关于本机')."""
        import difflib
        t = self._sq(text)
        scored = []
        for it in self.last_items:
            s = self._sq(it["text"])
            if s == t:
                scored.append((0, len(s), it))
            elif not exact and t in s:
                scored.append((1, len(s), it))
            elif fuzzy and not exact and len(t) >= 3:
                r = difflib.SequenceMatcher(None, t, s).ratio()
                # also compare against the best same-length window of a longer line
                if len(s) > len(t):
                    r = max(r, max(difflib.SequenceMatcher(None, t, s[i:i + len(t)]).ratio()
                                   for i in range(len(s) - len(t) + 1)))
                if r >= 0.75:
                    scored.append((2 + (1 - r), len(s), it))
        return [it for *_, it in sorted(scored, key=lambda x: (x[0], x[1]))]

    async def wait_text(self, text: str, timeout: float = 8.0, region=None) -> Optional[dict]:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            await self.look(region=region)
            hits = self.find(text)
            if hits:
                return hits[0]
            await asyncio.sleep(0.2)
        return None

    async def elements(self) -> list[str]:
        """Accessibility names of what is on screen (exact labels, switch states; no positions)."""
        from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit
        out = []
        async with AccessibilityAudit(self.rsd) as ax:
            async for el in ax.iter_elements():
                out.append(el.caption or el.spoken_description or "")
        return out

