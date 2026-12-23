"""Find on-screen elements by their accessibility name, with exact positions.

How (verified on iPadOS 27.2.1, 2026-12-16):
  * AccessibilityAudit (the Accessibility Inspector service, over USB) walks every element of the foreground app,
    including list rows that are scrolled off screen, and gives exact captions ("文稿 测试1, 已选择").
  * Moving the inspector focus to an element scrolls it into view, and with "show visuals" on the device draws a
    pale-green outline around it. We find that outline in the live video frame -> exact box -> tap its centre.
  * Known limits: the inspector stalls while a text field is being edited (hide the keyboard first); a few
    system lists (e.g. Settings search results) are not exposed; it cannot press elements itself.
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

import numpy as np
from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit, Direction, deserialize_object

PREFIXES = ("文稿 ", "文件夹 ")
EDGE_TOP, EDGE_BOTTOM = 0.02, 0.99          # outline touching the very top / bottom edge is cut off
STALL_HINT = ("accessibility does not respond: the keyboard may be open (press `key esc` or tap empty space), "
              "or the screen is locked")


def find_frame(img, step: int = 3):
    """(x1, y1, x2, y2) fractions of the inspector outline in IMG, or None.
    Colour mask (2 px pale-green line), max-pooled so thin lines survive, then the biggest ring-shaped component."""
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    m = (G - R > 15) & (G - R < 95) & (G - B > 8) & (G - B < 75) & (R > 90) & (G > 150)
    h0, w0 = (m.shape[0] // step) * step, (m.shape[1] // step) * step
    m = m[:h0, :w0].reshape(h0 // step, step, w0 // step, step).any(axis=(1, 3))
    H, W = m.shape
    seen = np.zeros_like(m)
    best = None
    for y0, x0 in zip(*np.nonzero(m)):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]; seen[y0, x0] = True
        y1 = y2 = y0; x1 = x2 = x0; n = 0
        while stack:
            y, x = stack.pop(); n += 1
            if y < y1: y1 = y
            if y > y2: y2 = y
            if x < x1: x1 = x
            if x > x2: x2 = x
            for yy in (y - 1, y, y + 1):
                for xx in (x - 1, x, x + 1):
                    if 0 <= yy < H and 0 <= xx < W and m[yy, xx] and not seen[yy, xx]:
                        seen[yy, xx] = True; stack.append((yy, xx))
        w, h = x2 - x1 + 1, y2 - y1 + 1
        if w < 5 or h < 5 or n / (2 * (w + h)) > 6:      # too small, or a filled blob (battery icon, switch)
            continue
        if y2 < H * 0.045:                                # inside the status bar: the green battery icon
            continue
        if best is None or w + h > best[0]:
            best = (w + h, x1, y1, x2, y2)
    if not best:
        return None
    _, x1, y1, x2, y2 = best
    return (round(float(x1) / W, 4), round(float(y1) / H, 4), round(float(x2 + 1) / W, 4), round(float(y2 + 1) / H, 4))


def name_of(caption: str) -> str:
    """'文稿 测试1, 已选择' -> '测试1'; '菜单, 按钮' -> '菜单'."""
    n = (caption or "").split(", ")[0]
    for p in PREFIXES:
        if n.startswith(p):
            return n[len(p):]
    return n


def matches(caption: str, name: str, contains: bool = False) -> bool:
    c = caption or ""
    if contains:
        return name in c
    return name_of(c) == name or c.split(", ")[0] == name or c == name


def _same_box(a, b, tol=0.006) -> bool:
    return bool(a and b) and all(abs(p - q) <= tol for p, q in zip(a, b))


def _center(b):
    return [round((b[0] + b[2]) / 2, 4), round((b[1] + b[3]) / 2, 4)]


class AX:
    """Persistent inspector session bound to a Phone (needs p.rsd, p.image(), p.wait_still())."""

    def __init__(self, phone):
        self.p = phone
        self.ax: Optional[AccessibilityAudit] = None
        self.items: list[tuple[str, object]] = []   # last snapshot: (caption, element) in screen order
        self.last_box = None
        self.last_id = None
        self.pre_box = None
        self.walk_end, self.walk_repeats = "none", 0

    # ---- session -----------------------------------------------------------------------------
    async def open(self):
        if self.ax is None:
            self.ax = AccessibilityAudit(self.p.rsd)
            await self.ax.__aenter__()
            await self.ax.set_app_monitoring_enabled(True)
            await self.ax.set_monitored_event_type()
            # an outline left behind by a session that was killed stays on screen until visuals are toggled
            await self.ax.set_show_visuals(False)
            await asyncio.sleep(0.15)
            await self.ax.set_show_visuals(True)
            self.last_box = None
        return self.ax

    async def close(self):
        """Hide the green outline and end the inspector session (the device looks normal again)."""
        if self.ax is not None:
            ax, self.ax = self.ax, None
            for f in (lambda: ax.set_show_visuals(False), lambda: ax.set_app_monitoring_enabled(False), ax.close):
                try:
                    await asyncio.wait_for(f(), 3)
                except Exception:  # noqa: BLE001
                    pass
        self.items = []
        self.last_box = self.last_id = None

    def _drain(self):
        q = self.ax._event_queue if self.ax else None
        while q is not None and not q.empty():
            q.get_nowait()

    async def _wait_focus(self, timeout: float):
        ax = self.ax
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            left = end - loop.time()
            if left <= 0:
                raise TimeoutError
            name, args = await asyncio.wait_for(ax._event_queue.get(), left)
            if name != "hostInspectorCurrentElementChanged:":
                continue
            payload = ax._extract_event_payload(args)
            data = deserialize_object(payload) if payload is not None else None
            if isinstance(data, list):
                data = data[0] if data else None
            if data is not None:
                return data

    async def _move(self, d: Direction):
        for attempt in (1, 2):
            await self.open()
            try:
                self._drain()
                await self.ax.move_focus(d)
                return await self._wait_focus(1.5 if attempt == 1 else 3)
            except (TimeoutError, asyncio.TimeoutError, OSError, ConnectionError):
                await self.close()          # stale inspector session: rebuild once
        raise TimeoutError(STALL_HINT)

    async def _first(self):
        """Focus the first element. If the focus is already there the device sends no event (looked like a stall):
        then step forward and back to read it."""
        await self.open()
        try:
            self._drain()
            await self.ax.move_focus(Direction.First)
            return await self._wait_focus(1.5)
        except (TimeoutError, asyncio.TimeoutError):
            pass
        except (OSError, ConnectionError):
            await self.close()
        await self._move(Direction.Next)
        return await self._move(Direction.Previous)

    async def _jump(self, el):
        """Focus a known element directly (0.02 s instead of walking). Returns the fresh focus info or None."""
        await self.open()
        try:                                 # where the outline is now: box() waits until it has moved away
            self.pre_box = find_frame(await self.p.image())
        except Exception:  # noqa: BLE001
            self.pre_box = None
        P = lambda v: {"ObjectType": "passthrough", "Value": v}  # noqa: E731
        arg = {"ObjectType": "AXAuditElement_v1", "Value": P({k: P(v) for k, v in el.element._fields.items()})}
        for attempt in (1, 2):
            try:
                self._drain()
                await asyncio.wait_for(self.ax._invoke("deviceInspectorFocusOnElement:", arg), 3)
                got = await self._wait_focus(1.5 if attempt == 1 else 2.5)
                if got.platform_identifier != el.platform_identifier:
                    await asyncio.sleep(0.3)          # a late event from an earlier move: read the next one
                    self._drain()
                    await asyncio.wait_for(self.ax._invoke("deviceInspectorFocusOnElement:", arg), 3)
                    got = await self._wait_focus(1.5)
                return got if got.platform_identifier == el.platform_identifier else None
            except (TimeoutError, asyncio.TimeoutError):
                # no event: the element probably has the focus already (the device reports changes only).
                # Move the focus one step away, then jump back.
                if attempt == 2:
                    return None
                try:
                    await self._move(Direction.Next)
                except Exception:  # noqa: BLE001
                    return None
            except Exception:  # noqa: BLE001
                return None
        return None

    # ---- reading -----------------------------------------------------------------------------
    async def snapshot(self, limit: int = 500, stop=None) -> list[str]:
        """Walk every element of the foreground screen in order. Returns the captions (and caches the elements).
        STOP(caption) -> True ends the walk early (so a long list is not scrolled to its end)."""
        # List rows reuse their element ids while the list scrolls, so an id alone does not mean "seen". The walk
        # wraps around at the end (last element -> first element): stop when the first element comes round again.
        # walk_end says how the walk ended: "wrapped" (came round to the first element: everything was visited),
        # "stopped" (STOP said so), "stuck" (the same elements again and again) or "limit". walk_repeats counts
        # elements met twice: a repeat can also be a second row with the same name and a reused id, so a walk
        # with repeats is not proof of a complete list.
        items, seen, repeats = [], set(), 0
        self.walk_end, self.walk_repeats = "limit", 0
        el = await self._first()
        first_key = (el.platform_identifier, el.caption or "")
        for _ in range(limit):
            key = (el.platform_identifier, el.caption or "")
            if items and key == first_key:
                self.walk_end = "wrapped"
                break
            if key in seen:
                repeats += 1                 # stuck on one element, or walking the same stretch again
                self.walk_repeats += 1
                if repeats >= 6:
                    self.walk_end = "stuck"
                    break
            else:
                repeats = 0
                seen.add(key)
                items.append((el.caption or "", el))
                if stop and stop(el.caption or ""):
                    self.walk_end = "stopped"
                    break
            el = await self._move(Direction.Next)
        self.items = items
        return [c for c, _ in items]

    def _pick(self, name, nth=0, contains=False, after=None):
        start = 0
        if after is not None:
            idx = [i for i, (c, _) in enumerate(self.items) if matches(c, after)]
            if not idx:
                return None
            start = idx[0] + 1
        k = 0
        for i in range(start, len(self.items)):
            if matches(self.items[i][0], name, contains):
                if k == nth:
                    return i
                k += 1
        return None

    async def focus(self, name, nth=0, contains=False, after=None, fresh=False):
        """Put the inspector focus on NAME. Uses the cached snapshot first, re-walks if needed.
        Returns (index, fresh focus info) or (None, None)."""
        for walk in ((True,) if fresh else (False, True)):
            if walk or not self.items:
                await self.snapshot()
            i = self._pick(name, nth, contains, after)
            if i is None:
                continue
            want = self.items[i][1]
            info = await self._jump(want)
            if info is None or info.platform_identifier != want.platform_identifier:
                if walk:                     # direct jumps fail in some pop-ups: walk the focus there instead
                    info = await self._walk_to(want, i)
            if info is not None and info.platform_identifier == want.platform_identifier \
                    and matches(info.caption, name, contains):
                self.items[i] = (info.caption or "", info)
                return i, info
        return None, None

    async def _walk_to(self, want, index: int):
        el = await self._first()
        for _ in range(index + 8):
            if el.platform_identifier == want.platform_identifier:
                return el
            el = await self._move(Direction.Next)
        return el if el.platform_identifier == want.platform_identifier else None

    async def box(self, el_id, timeout: float = 2.5):
        """Outline of the focused element once it is drawn and steady (focus may have scrolled the list)."""
        await self.p.wait_still(0.25, 3)
        t0 = time.monotonic()
        prev = None
        while time.monotonic() - t0 < timeout:
            b = find_frame(await self.p.image())
            moved_to_new = el_id != self.last_id
            stale = moved_to_new and time.monotonic() - t0 < 1.5 and \
                (_same_box(b, self.last_box) or _same_box(b, self.pre_box))
            if b and not stale and _same_box(b, prev):
                self.last_box, self.last_id = b, el_id
                return b
            prev = b
            await asyncio.sleep(0.12)
        return None

    async def locate(self, name, nth=0, contains=False, after=None, fresh=False) -> dict:
        """Find NAME, scroll it into view, return {caption, box, center, index} or {not_found}."""
        i, info = await self.focus(name, nth, contains, after, fresh)
        if info is None and any(matches(c, name, contains) for c, _ in self.items):
            # it is on screen, the jump just did not land (happens now and then): one more fresh try
            await asyncio.sleep(0.3)
            i, info = await self.focus(name, nth, contains, after, fresh=True)
        if info is None:
            return {"not_found": name, "on_screen": [name_of(c) for c, _ in self.items][:60]}
        r = await self._boxed(i, info)
        if "center" in r and not matches(r["caption"], name, contains):   # never hand back another element
            return {"error": f"asked for {name!r} but the focus is on {r['caption']!r}; not using it"}
        return r

    async def _boxed(self, i, info) -> dict:
        """Box of the focused element. A box cut off by the screen edge (e.g. a list header scrolled out of view:
        focus does not scroll headers back) is not trusted: scroll towards it, re-focus, look again."""
        for k in range(3):
            b = await self.box(info.platform_identifier)
            if b is None:
                return {"error": f"found {info.caption!r} but could not see its outline", "caption": info.caption}
            top, bottom = b[1] < EDGE_TOP, b[3] > EDGE_BOTTOM
            if not (top or bottom) and b[3] - b[1] >= 0.012:
                return {"caption": info.caption, "box": b, "index": i, "center": _center(b)}
            if k == 2:
                break
            await self.p.scroll("up" if top else "down", amount=0.35, x=(b[0] + b[2]) / 2)
            self.last_box = None
            again = await self._jump(info)
            if again is None or again.platform_identifier != info.platform_identifier \
                    or (again.caption or "") != (info.caption or ""):
                return {"error": f"lost the focus on {info.caption!r} while scrolling it into view", "caption": info.caption}
            info = again
        return {"error": f"{info.caption!r} is at the edge of the screen and could not be brought into view; "
                         f"scroll it into view first", "caption": info.caption}

    async def locate_index(self, index: int) -> dict:
        """Focus the snapshot element at INDEX (e.g. the unlabeled button right after a folder name) with its box."""
        if not 0 <= index < len(self.items):
            return {"not_found": f"no element #{index}"}
        info = await self._jump(self.items[index][1])
        if info is None:
            return {"not_found": f"could not focus element #{index}"}
        self.items[index] = (info.caption or "", info)
        return await self._boxed(index, info)

    async def caption_now(self, index: int) -> Optional[str]:
        """Fresh caption of a snapshot element (e.g. to check it now says 已选择)."""
        if not 0 <= index < len(self.items):
            return None
        info = await self._jump(self.items[index][1])
        if info is None:
            return None
        self.items[index] = (info.caption or "", info)
        return info.caption
