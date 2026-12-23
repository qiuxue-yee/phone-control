"""Touch: by accessibility name (verified), by position or OCR text, gestures, buttons, wake."""
from __future__ import annotations

from .base import *  # noqa: F401,F403


class TouchMixin:
    # ---- by name (accessibility): the main way to find and tap things -----------------
    @property
    def ax(self):
        if self._ax is None:
            from phone_control.axloc import AX
            self._ax = AX(self)
        return self._ax

    async def screen(self) -> str:
        """Everything on the current screen, in order, with exact names and states. One line per element."""
        from phone_control.axloc import name_of
        caps = await self.ax.snapshot()
        lines = []
        for i, c in enumerate(caps):
            parts = c.split(", ")
            head = parts[0] if parts[0] else "(无名字)"
            rest = [x for x in parts[1:] if x not in ("静态文本",)]
            lines.append(f"{i:>3} {head}" + (f"  [{', '.join(rest)}]" if rest else ""))
        return "\n".join(lines)

    async def _thumb(self):
        import numpy as np
        img = (await self.image()).convert("L").resize((240, 168))
        return np.asarray(img, dtype=np.int16)

    async def _tap_verified(self, x: float, y: float, what: str, relocate=None, tries: int = 3) -> dict:
        """Tap, then make sure the screen reacted. A tap with no visible effect did nothing, so it is safe to
        repeat (re-locating first). Gives up after TRIES."""
        import numpy as np
        for k in range(tries):
            if y < 0.04:                       # the status bar: a tap there scrolls lists to the top, never ours
                return {"error": f"{what!r} seems to be under the status bar (y={y:.3f}); not tapping"}
            before = await self._thumb()
            nx, ny = _TO_NATIVE[self.orientation](x, y)
            await self._indigo.tap(nx, ny, hold=0.05)
            self._log(f"tap {x:.3f},{y:.3f} [{what}]")
            await self.wait_still(0.3, 3)
            changed = int((np.abs(await self._thumb() - before) > 18).sum())
            if changed >= 6:
                return {"tapped": what, "at": [x, y], "tries": k + 1}
            if relocate and k < tries - 1:
                r = await relocate()
                if "center" not in r:
                    return {"error": f"tap on {what!r} had no effect, then lost it: {r}"}
                x, y = r["tap_at"]
        return {"error": f"tapping {what!r} had no visible effect after {tries} tries", "at": [x, y]}

    @staticmethod
    def _is_row(r: dict) -> bool:
        return (r.get("caption") or "").startswith(("文稿 ", "文件夹 "))

    def _text_hits(self, name: str) -> list[dict]:
        """OCR lines that read NAME (exactly, or nearly: OCR drops / swaps a character now and then)."""
        import difflib
        want = self._sq(name)
        out = []
        for it in self.last_items:
            t = self._sq(it["text"])
            if len(t) == len(want) + 1 and t[0] in ICON_MISREADS and t[1:] == want:
                t = t[1:]                    # a folder / file icon read as one extra character in front
            if t == want or (len(want) >= 4 and difflib.SequenceMatcher(None, want, t).ratio() >= 0.85):
                out.append(it)
        return out

    async def _row_point(self, r: dict, name: str) -> tuple[Optional[list[float]], Optional[str]]:
        """Where to tap a list row, from what the screen shows NOW: wait until nothing moves, read the text,
        and take the line that reads NAME on the outline's row. The outline alone can be late or the list can
        still be scrolling, which once put a tap on the neighbouring row. Returns (point, None) or (None, why)."""
        from phone_control.axloc import name_of
        nm = name_of(r.get("caption") or "") or name
        await self.wait_still(0.5, 4)
        await self.look(wait=False)
        b = r["box"]
        cy = (b[1] + b[3]) / 2
        hits = [h for h in self._text_hits(nm) if h["y"] > 0.045]
        if not hits:                         # short labels get missed: read the outline's column again, enlarged
            await self.look(region=(max(0, b[0] - 0.01), 0.06, min(1, b[2] + 0.01), 0.95), wait=False, zoom=2)
            hits = [h for h in self._text_hits(nm) if h["y"] > 0.045]
        if len(hits) == 1:                   # the name is on screen exactly once: that is the row
            return [hits[0]["x"], hits[0]["y"]], None
        near = [h for h in hits if b[0] - 0.02 <= h["x"] <= b[2] + 0.02 and abs(h["y"] - cy) < 0.05]
        if len(near) == 1:
            return [near[0]["x"], near[0]["y"]], None
        if hits:
            return None, f"{nm!r} shows up {len(hits)} times on screen; not sure which row; not tapping"
        seen = [it["text"] for it in self.last_items if abs(it["y"] - cy) < 0.04][:3]
        return None, f"cannot read {nm!r} on screen (the outline's row reads {seen}); not tapping"

    async def _pull_and_find(self, r: dict, name: str) -> tuple[Optional[list[float]], Optional[str]]:
        """The focus puts a row at the top of its list, which can be UNDER a sticky header (the search bar of
        GoodNotes' move dialog). The list is then scrolled away from its top, so pulling it down scrolls it (it
        does not close the sheet). Re-focusing would scroll the row back under the header, so after the pull trust
        the text alone: the name must show exactly once (or sit between its two named neighbours)."""
        from phone_control.axloc import name_of
        cx = (r["box"][0] + r["box"][2]) / 2
        await self.swipe(cx, 0.42, cx, 0.68)
        await self.wait_still(0.5, 3)
        full = await self.look(wait=False)
        nm = name_of(r.get("caption") or "") or name
        hits = [h for h in self._text_hits(nm) if h["y"] > 0.045]
        if not hits:                                  # read the outline's column again, enlarged
            b = r["box"]
            await self.look(region=(max(0, b[0] - 0.01), 0.06, min(1, b[2] + 0.01), 0.95), wait=False, zoom=2)
            hits = [h for h in self._text_hits(nm) if h["y"] > 0.045]
        if len(hits) == 1:
            return [hits[0]["x"], hits[0]["y"]], None
        if hits:
            return None, f"after pulling the list down, {name!r} shows up {len(hits)} times; not tapping"
        self.last_items = full
        pt = self._between_neighbours(r)
        return (pt, None) if pt else (None, f"cannot read {name!r} on screen even after pulling the list down; "
                                            f"not tapping")

    def _between_neighbours(self, r: dict) -> Optional[list[float]]:
        """OCR misses some short labels (white '_测试' on dark grey). If the named elements just before and just
        after it in the accessibility order are each read exactly once, one row apart, the row is between them."""
        from phone_control.axloc import name_of
        items, i = self.ax.items, r.get("index")
        if i is None or not (0 < i < len(items) - 1):
            return None

        def named(j, step):
            while 0 <= j < len(items):
                nm = name_of(items[j][0])
                if nm and nm != "按钮":
                    return nm
                j += step
            return None
        before, after = named(i - 1, -1), named(i + 1, 1)
        if not before or not after:
            return None
        hb, ha = self._text_hits(before), self._text_hits(after)
        if len(hb) != 1 or len(ha) != 1:
            return None
        gap = ha[0]["y"] - hb[0]["y"]
        if not (0.07 <= gap <= 0.14) or abs(ha[0]["x"] - hb[0]["x"]) > 0.15:   # exactly one row between them
            return None
        b = r["box"]
        return [round((b[0] + b[2]) / 2, 4), round((hb[0]["y"] + ha[0]["y"]) / 2, 4)]

    async def _row_still_there(self, pt: list[float], name: str) -> bool:
        await self.wait_still(0.4, 3)
        await self.look(region=(0.25, max(0, pt[1] - 0.05), 1, min(1, pt[1] + 0.05)), wait=False)
        return any(abs(h["y"] - pt[1]) < 0.03 for h in self._text_hits(name))

    @staticmethod
    def _tap_point(r: dict) -> list[float]:
        b = r["box"]
        if "开关" in (r.get("caption") or ""):         # switch cell: the row centre does not toggle it
            return [round(b[2] - 0.025, 4), r["center"][1]]
        return r["center"]

    async def tap_name(self, name: str, nth: int = 0, contains: bool = False, after: Optional[str] = None,
                       confirm: bool = False) -> dict:
        """Tap the element called NAME (exact accessibility name; 文稿/文件夹 prefixes optional).
        AFTER: only look below the element called AFTER (e.g. a 'final' inside a given folder)."""
        async def find():
            r = await self.ax.locate(name, nth, contains, after)
            if "center" not in r and "lost the focus" in str(r.get("error", "")):
                r = await self.ax.locate(name, nth, contains, after, fresh=True)
            if "center" in r:
                # list rows and plain text labels: tap where the name is READ on screen. A row can sit under a
                # sticky header (a search bar) while its outline still points there.
                if self._is_row(r) or "静态文本" in (r.get("caption") or ""):
                    pt, bad = await self._row_point(r, name)
                    if bad and "cannot read" in bad and r["box"][1] < 0.45:
                        pt, bad = await self._pull_and_find(r, name)
                    if bad:
                        return {"error": f"not tapping {name!r}: {bad}"}
                    r["tap_at"] = pt
                else:
                    r["tap_at"] = self._tap_point(r)
            return r
        r = await find()
        if "center" not in r and "could not see its outline" in str(r.get("error", "")):
            # no green outline drawn for this element: fall back to finding its name with OCR
            hits = []
            for k in range(3):                 # `screen` walks lists to their end: headers may be scrolled away
                await self.look()
                hits = [h for h in self.find(name, exact=not contains, fuzzy=False) if h["y"] > 0.045]
                if hits or k == 2:
                    break
                await self.scroll("up", amount=0.6, x=0.65)
            if hits:
                d = is_dangerous(hits[0]["text"]) or is_dangerous(r.get("caption") or "")
                if d and not confirm:
                    return {"blocked": f"'{hits[0]['text']}' looks like a {d} action. Ask the user in chat; only "
                                       f"after they say yes, repeat with --confirm"}
                out = await self._tap_verified(hits[0]["x"], hits[0]["y"], what=f"{name} (OCR)")
                out["via"] = "ocr (no outline)"
                return out
            r["hint"] = "no outline and the name is not visible as text; try `tap-text <the visible label>`"
        if "center" not in r:
            return r
        d = is_dangerous(r["caption"])
        if d and not confirm:
            return {"blocked": f"'{r['caption']}' looks like a {d} action. Ask the user in chat; only after they "
                               f"say yes, repeat with --confirm"}
        out = await self._tap_verified(*r["tap_at"], what=r["caption"], relocate=find)
        if d:
            self._log(f"CONFIRMED dangerous tap: {r['caption']}")
        return out

    async def expand(self, name: str, after: Optional[str] = None) -> dict:
        """Tap the unlabeled button that follows NAME on the same row (e.g. a folder's disclosure arrow)."""
        r = await self.ax.locate(name, after=after)
        if "center" not in r:
            return r
        n = await self.ax.locate_index(r["index"] + 1)
        if "center" not in n:
            return n
        if (n["caption"] or "").split(", ")[0] not in ("", "按钮"):
            return {"error": f"the element after {name!r} is {n['caption']!r}, not an unlabeled button; not tapping"}
        if r["box"][1] - 0.01 <= n["center"][1] <= r["box"][3] + 0.01:
            pt, bad = await self._row_point(r, name)        # is the row really where its outline says?
            if not bad:
                return await self._tap_verified(n["center"][0], pt[1], what=f"button after {name}")
        # the row slid under a sticky header (GoodNotes' move dialog): pull the list down, find the row by its
        # text, and tap the button's column on that row
        if n["center"][0] <= r["box"][0] + 0.1:
            return {"error": f"the element after {name!r} is not to the right of it; not tapping"}
        if r["box"][1] >= 0.45:                             # not the under-the-header case: don't guess
            return {"error": f"cannot tell where the row of {name!r} is; not tapping"}
        pt, bad = await self._pull_and_find(r, name)
        if bad:
            return {"error": f"not tapping the button after {name!r}: {bad}"}
        return await self._tap_verified(n["center"][0], pt[1], what=f"button after {name}")

    async def _ticked(self, box, y: Optional[float] = None) -> bool:
        """Does the row in BOX show the blue selection tick (select mode)? The tick sits at the row's left end.
        Read from the picture: the accessibility 已选择 state can lag by seconds."""
        import numpy as np
        await self.wait_still(0.3, 2)
        img = await self.image()
        W, H = img.size
        cy = y if y is not None else (box[1] + box[3]) / 2      # Y: where the row's name was read (outlines lag)
        x0, x1 = max(0, box[0] - 0.01), min(1, box[0] + 0.04)    # the tick only, not the (light blue) folder icon
        y0, y1 = max(0, cy - 0.03), min(1, cy + 0.03)
        a = np.asarray(img.convert("RGB").crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H))), dtype=np.int16)
        r, g, b = a[..., 0], a[..., 1], a[..., 2]
        blue = (b > 200) & (r < 70) & (g > 90) & (g < 160)        # system blue ~ (10, 125, 250); folders ~ (134, 194, 253)
        return int(blue.sum()) >= max(60, a.shape[0] * a.shape[1] // 40)

    async def select(self, names: list[str], after: Optional[str] = None) -> dict:
        """In a list's select mode: tap each of NAMES until its accessibility state says 已选择. Never swipes."""
        done, failed, why = [], [], {}
        tapped = []

        async def tap_once(nm) -> bool:
            r = await self.ax.locate(nm, after=after)
            if "center" not in r and "lost the focus" in str(r.get("error", "")):
                r = await self.ax.locate(nm, after=after, fresh=True)
            if "center" not in r:
                why[nm] = r.get("error") or f"not found ({nm})"; return False
            if "已选择" in r["caption"]:
                return True
            if is_dangerous(r["caption"]):
                why[nm] = f"looks dangerous: {r['caption']}"; return False
            pt, bad = await self._row_point(r, nm) if self._is_row(r) else (r["center"], None)
            if bad:
                why[nm] = bad; return False
            if await self._ticked(r["box"], pt[1]):   # the picture shows it selected already: never tap it off
                return True
            t = await self._tap_verified(*pt, what=r["caption"], tries=1)
            if "error" in t:
                why[nm] = t["error"]; return False
            tapped.append(nm)
            return True

        for nm in names:
            await tap_once(nm)
        # the 已选择 state shows up late and only in a fresh walk: check everything once at the end,
        # and tap again only what is certainly still unselected (never toggles a selected one off)
        from phone_control.axloc import matches

        async def states():
            await asyncio.sleep(0.6)
            caps = await self.ax.snapshot()
            return {nm: next((c for c in caps if matches(c, nm)), None) for nm in names}
        st = await states()
        # also give items that could not be found the first time one more try (they were never tapped)
        again = [nm for nm in names if st[nm] and "已选择" not in st[nm]
                 and not why.get(nm, "").startswith("looks dangerous")]
        for nm in again:
            why.pop(nm, None)
            await tap_once(nm)
        if again:
            st = await states()
        for nm in names:
            if st[nm] and "已选择" in st[nm]:
                done.append(nm); why.pop(nm, None)
                continue
            r = await self.ax.locate(nm, after=after)        # the accessibility state can lag: ask the picture
            pt, bad = await self._row_point(r, nm) if "center" in r else (None, "not found")
            if not bad and await self._ticked(r["box"], pt[1]):
                done.append(nm); why.pop(nm, None)
            else:
                failed.append(nm); why.setdefault(nm, f"not selected (now: {st[nm]!r})")
        out = {"selected": done}
        if failed:
            out["failed"] = failed
            out["why"] = why
        return out

    async def state(self, name: str, after: Optional[str] = None) -> dict:
        """Fresh accessibility caption of NAME (to check 已选择, a switch's 0/1, a button's text)."""
        i, info = await self.ax.focus(name, after=after, fresh=True)
        if not info:
            return {"not_found": name}
        out = {"caption": info.caption}
        if (info.caption or "").startswith(("文稿 ", "文件夹 ")):   # list row: also what the picture shows
            r = await self.ax.locate(name, after=after)
            pt, bad = await self._row_point(r, name) if "center" in r else (None, r.get("error") or "not found")
            out["ticked"] = await self._ticked(r["box"], pt[1]) if not bad else f"unknown ({bad})"
        return out

    async def wait_name(self, name: str, timeout: float = 8, contains: bool = False) -> dict:
        from phone_control.axloc import matches
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            # stop at the first match: walking on would scroll a long list to its end
            caps = await self.ax.snapshot(stop=lambda c: matches(c, name, contains))
            hit = [c for c in caps if matches(c, name, contains)]
            if hit:
                return {"found": hit[0]}
            await asyncio.sleep(0.3)
        return {"not_found": name}

    # ---- hands -------------------------------------------------------------
    def _danger_at(self, x: float, y: float) -> Optional[str]:
        for it in self.last_items:
            if abs(it["x"] - x) <= it["w"] / 2 + 0.01 and abs(it["y"] - y) <= it["h"] / 2 + 0.01:
                w = is_dangerous(it["text"])
                if w:
                    return f"{it['text']} ({w})"
        return None

    async def tap(self, x: float, y: float, hold: float = 0.05, force: bool = False) -> dict:
        if not force:
            await self.look(wait=False)          # fresh text under the finger for the danger check
        danger = self._danger_at(x, y)
        if danger and not force:
            return {"blocked": f"'{danger}' looks like a delete/pay/send action; ask the user, then retry with --confirm"}
        nx, ny = _TO_NATIVE[self.orientation](x, y)
        await self._indigo.tap(nx, ny, hold=hold)
        self._log(f"tap {x:.3f},{y:.3f}{' FORCED ' + danger if danger else ''}")
        return {"tapped": [x, y]}

    async def tap_text(self, text: str, nth: int = 0, exact: bool = False, force: bool = False,
                       refresh: bool = True) -> dict:
        if refresh or not self.last_items:
            await self.look()
        hits = self.find(text, exact=exact)
        if len(hits) <= nth:
            return {"not_found": text, "visible": [it["text"] for it in self.last_items][:40]}
        it = hits[nth]
        if is_dangerous(it["text"]) and not force:
            return {"blocked": f"'{it['text']}' looks like a delete/pay/send action; ask the user, then retry with --confirm"}
        x = _word_x(it, text)
        await self.tap(x, it["y"], force=True)
        return {"tapped": it} if x == it["x"] else {"tapped": it, "at_word": round(x, 4)}

    async def long_press(self, x: float, y: float, seconds: float = 0.8) -> dict:
        return await self.tap(x, y, hold=seconds)

    async def swipe(self, x1, y1, x2, y2, duration: float = 0.45, settle: float = 0.3) -> dict:
        """Drag; the finger rests at the end before lifting so lists stop where it stopped."""
        from pymobiledevice3.remote.core_device.hid_service import (
            DIGITIZER_EVENT_START, DIGITIZER_EVENT_POSITION, DIGITIZER_EVENT_END)
        a = _TO_NATIVE[self.orientation](x1, y1); b = _TO_NATIVE[self.orientation](x2, y2)
        steps = 20
        await self._indigo.send_digitizer(a[0], a[1], DIGITIZER_EVENT_START)
        for i in range(1, steps + 1):
            t = i / steps
            await asyncio.sleep(duration / steps)
            await self._indigo.send_digitizer(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, DIGITIZER_EVENT_POSITION)
        for _ in range(int(settle / 0.05)):
            await asyncio.sleep(0.05)
            await self._indigo.send_digitizer(b[0], b[1], DIGITIZER_EVENT_POSITION)
        await self._indigo.send_digitizer(b[0], b[1], DIGITIZER_EVENT_END)
        self._log(f"swipe {x1:.2f},{y1:.2f}->{x2:.2f},{y2:.2f}")
        return {"swiped": [x1, y1, x2, y2]}

    async def drag(self, points: list[tuple[float, float]], press: float = 0.0, hold: float = 0.3,
                   seg: float = 0.5) -> dict:
        """One finger through several points: press at the first (rest PRESS s there: a long-press drag), move to
        each next point in SEG s, rest HOLD s at the last (a list keeps auto-scrolling while the finger rests at
        its edge: photo drag-select), lift. Points are screen fractions."""
        from pymobiledevice3.remote.core_device.hid_service import (
            DIGITIZER_EVENT_START, DIGITIZER_EVENT_POSITION, DIGITIZER_EVENT_END)
        nat = [_TO_NATIVE[self.orientation](x, y) for x, y in points]
        await self._indigo.send_digitizer(nat[0][0], nat[0][1], DIGITIZER_EVENT_START)
        for _ in range(int(press / 0.05)):
            await asyncio.sleep(0.05)
            await self._indigo.send_digitizer(nat[0][0], nat[0][1], DIGITIZER_EVENT_POSITION)
        for a, b in zip(nat, nat[1:]):
            steps = max(8, int(seg / 0.025))
            for i in range(1, steps + 1):
                t = i / steps
                await asyncio.sleep(seg / steps)
                await self._indigo.send_digitizer(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
                                                  DIGITIZER_EVENT_POSITION)
        end = nat[-1]
        for _ in range(int(hold / 0.05)):
            await asyncio.sleep(0.05)
            await self._indigo.send_digitizer(end[0], end[1], DIGITIZER_EVENT_POSITION)
        await self._indigo.send_digitizer(end[0], end[1], DIGITIZER_EVENT_END)
        self._log(f"drag {' -> '.join(f'{x:.2f},{y:.2f}' for x, y in points)} press={press} hold={hold}")
        return {"dragged": [list(p) for p in points], "press": press, "hold": hold}

    async def scroll(self, direction: str = "down", amount: float = 0.45, x: float = 0.5) -> dict:
        y0, y1 = (0.5 + amount / 2, 0.5 - amount / 2) if direction == "down" else (0.5 - amount / 2, 0.5 + amount / 2)
        return await self.swipe(x, y0, x, y1)

    async def _pane_edge(self) -> float:
        """x of the split-view divider (sidebar | content) if there is one, else 0."""
        import numpy as np
        g = np.asarray((await self.image()).convert("L"), dtype=np.float32)
        H, W = g.shape
        band = g[int(H * 0.15):int(H * 0.95)]
        col = np.median(band, axis=0)
        lo, hi = int(W * 0.18), int(W * 0.48)
        step = np.abs(col[lo + 3:hi + 3] - col[lo - 3:hi - 3])
        i = int(step.argmax())
        return (lo + i + 4) / W if step[i] > 12 else 0.0

    async def back(self) -> dict:
        """Go back one screen: the 返回 button if accessibility shows one, else swipe from the pane's edge."""
        try:
            r = await self.tap_name("返回")
            if "tapped" in r:
                return {"back": "返回 button"}
        except TimeoutError:
            pass
        edge = await self._pane_edge()
        x0 = edge + 0.012 if edge else 0.003      # just inside the pane: ON the divider it resizes the sidebar
        await self.swipe(x0, 0.5, x0 + 0.45, 0.5, duration=0.3, settle=0)
        return {"back": f"swipe from x={x0:.3f}"}

    async def seek(self, text: str, x: float = 0.5, max_scrolls: int = 8, tap: bool = True) -> dict:
        """Scroll the column at X until TEXT shows up (down, then up); tap it if TAP."""
        for direction in ("down", "up"):
            previous = None
            for _ in range(max_scrolls + 1):
                await self.look()
                hits = [h for h in self.find(text) if abs(h["x"] - x) < 0.25]
                if hits:
                    if tap:
                        if is_dangerous(hits[0]["text"]):
                            return {"blocked": f"'{hits[0]['text']}' looks like a delete/pay/send action; ask the user"}
                        await self.tap(hits[0]["x"], hits[0]["y"], force=True)
                        return {"tapped": hits[0]}
                    return {"found": hits[0]}
                column = {self._sq(it["text"]) for it in self.last_items if abs(it["x"] - x) < 0.25}
                if previous is not None and len(column & previous) >= 0.7 * max(len(column), 1):
                    break                         # the list did not move: reached its end
                previous = column
                await self.scroll(direction, x=x)
        return {"not_found": text}

    async def button(self, name: str = "home") -> dict:
        from pymobiledevice3.cli.developer.core_device import ButtonName
        from pymobiledevice3.remote.core_device.hid_service import HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP
        page, code, hold = ButtonName(name).usage()
        await self._indigo.send_button(page, code, HID_BUTTON_STATE_DOWN)
        await asyncio.sleep(max(hold, 0.05))
        await self._indigo.send_button(page, code, HID_BUTTON_STATE_UP)
        self._log(f"button {name}")
        return {"button": name}

    async def home(self) -> dict:
        return await self.button("home")

    async def ensure_awake(self) -> Optional[dict]:
        """If the device is locked: wake it (home button, then swipe up). Never types a passcode.
        Returns None when awake, or an error dict when it stays locked."""
        if not await self.is_locked():
            return None
        for k in range(3):
            await self.button("home")
            await asyncio.sleep(0.8)
            if not await self.is_locked():
                self._log("woke the locked device"); await asyncio.sleep(0.5)
                return None
            await self.swipe(0.5, 0.995, 0.5, 0.45, duration=0.25, settle=0)
            await asyncio.sleep(0.8)
            if not await self.is_locked():
                self._log("woke the locked device (swipe)"); await asyncio.sleep(0.5)
                return None
        return {"error": "iPad 锁着，叫不醒（可能要密码）。请你解锁一下，再重做这一步。 / the device is locked; "
                         "please unlock it (the tool never types passcodes)"}

