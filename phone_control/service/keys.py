"""Keyboard (serve-web's virtual keyboard) and clipboard."""
from __future__ import annotations

from .base import *  # noqa: F401,F403


class KeysMixin:
    # ---- keyboard (sent through serve-web's virtual keyboard) ----------------
    def _keys(self, usages: list[int]):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{self.stream_port}/key", data=json.dumps({"usages": usages}).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
        self.sent += 1

    async def key(self, combo: str) -> dict:
        """Press a combo like 'cmd+space', 'enter', 'esc', 'cmd+v', 'tab', 'backspace'."""
        from pymobiledevice3.remote.core_device import hid_service as h
        names = {"cmd": h.KEY_LEFT_GUI, "shift": h.KEY_LEFT_SHIFT, "ctrl": h.KEY_LEFT_CTRL, "alt": h.KEY_LEFT_ALT,
                 "option": h.KEY_LEFT_ALT, "enter": h.KEY_ENTER, "return": h.KEY_ENTER, "esc": h.KEY_ESC,
                 "space": h.KEY_SPACE, "tab": h.KEY_TAB, "backspace": h.KEY_BACKSPACE, "delete": h.KEY_BACKSPACE,
                 "up": h.KEY_UP, "down": h.KEY_DOWN, "left": h.KEY_LEFT, "right": h.KEY_RIGHT}
        usages = []
        for part in combo.lower().split("+"):
            if part in names:
                usages.append(names[part])
            elif len(part) == 1 and part in h.ASCII_TO_HID:
                usages.append(h.ASCII_TO_HID[part][0])
            else:
                raise ValueError(f"unknown key {part!r}")
        mods = [u for u in usages if u >= 0xE0]
        await asyncio.to_thread(self._keys, mods) if mods else None
        await asyncio.sleep(0.04)
        await asyncio.to_thread(self._keys, usages); await asyncio.sleep(0.06)
        await asyncio.to_thread(self._keys, [])
        self._log(f"key {combo}")
        return {"key": combo}

    async def type_text(self, text: str, keys: bool = False) -> dict:
        """Type into the focused field. Default: clipboard + Cmd+V (immune to the Chinese IME).
        KEYS=True presses keys one by one (only for fields that refuse paste; IME may turn letters into pinyin)."""
        from pymobiledevice3.remote.core_device import hid_service as h
        await self.wait_still(0.3, 2.5)          # let a just-tapped field finish opening
        if keys and self.frames and all(ch in h.ASCII_TO_HID for ch in text):
            for ch in text:
                usage, shift = h.ASCII_TO_HID[ch]
                if shift:
                    await asyncio.to_thread(self._keys, [h.KEY_LEFT_SHIFT]); await asyncio.sleep(0.03)
                await asyncio.to_thread(self._keys, [h.KEY_LEFT_SHIFT, usage] if shift else [usage])
                await asyncio.sleep(0.03)
                await asyncio.to_thread(self._keys, [])
        else:
            # the clipboard may hold something prepared on purpose (12-20: the list a shortcut reads): keep its text and
            # put it back once the paste is in. A clipboard without text (a picture) cannot be kept: said in the answer.
            try:
                before = await self.get_clipboard()
            except Exception:  # noqa: BLE001
                before = None
            await self.set_clipboard(text)
            await asyncio.sleep(0.1)
            await self.key("cmd+v")
            if before is not None and before != text:
                await asyncio.sleep(0.4)                 # the app reads the clipboard after the key: let it finish
                try:
                    await self.set_clipboard(before)
                    kept = "kept"
                except Exception as e:  # noqa: BLE001
                    kept = f"not put back: {type(e).__name__}"
            else:
                kept = "kept" if before is not None else "had no text; now holds the typed text"
            self._log(f"type {text[:40]!r}")
            return {"typed": text, "clipboard": kept}
        self._log(f"type {text[:40]!r}")
        return {"typed": text}

    async def clear_field(self) -> dict:
        """Select all in the focused field and delete it."""
        await self.key("cmd+a"); await asyncio.sleep(0.1)
        return await self.key("backspace")

    async def set_clipboard(self, text: str) -> dict:
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService
        async with PasteboardService(self.rsd) as pb:
            await pb.set_text(text)
        return {"clipboard": "set"}

    async def get_clipboard(self) -> Optional[str]:
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService
        async with PasteboardService(self.rsd) as pb:
            return await pb.get_text()

