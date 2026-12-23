"""Touch and button input, two ways. Coordinates are the panel's native space, 0..1 (Frame.to_device).

* HttpHID: serve-web's /touch and /button over one kept-alive connection (no tunnel of our own). Default.
* IndigoHID: CoreDevice's Indigo service over this process's own tunnel (or the phone service's); unaffected
  when serve-web restarts its stream session (which drops serve-web's input for ~0.7 s).
Measured 2026-12-17 on the USB iPad, 3 rounds each: a list follows a 0.3 s drag after 117 ms (serve-web) /
128 ms (Indigo); a Settings tap shows after 191 / 203 ms. No speed reason to prefer either.

Every call sends exactly one event; a failure raises ControlError and is never resent.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import threading
import time
from typing import Optional


class ControlError(RuntimeError):
    """The gesture may or may not have reached the device; it was not repeated. `sent`: False = certainly nothing
    sent (refused before the commit point), True = the gesture had started (outcome unknown), None = not known."""
    sent = None


BUTTONS = {"home", "lock", "volume-up", "volume-down", "mute"}


class HttpHID:
    name = "serve-web"

    def __init__(self, port: int):
        self.port = port
        self._conn: Optional[http.client.HTTPConnection] = None

    def _c(self) -> http.client.HTTPConnection:
        # a new loopback connection costs ~15 ms on Windows; a request on an open one < 1 ms
        if self._conn is None:
            self._conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        return self._conn

    def post(self, path: str, obj: dict):
        c = self._c()
        try:
            c.request("POST", path, body=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
            r = c.getresponse()
            data = r.read()
        except (OSError, http.client.HTTPException) as e:
            c.close()
            self._conn = None                  # the next event opens a new connection; this one is not resent
            raise ControlError(f"{path}: {type(e).__name__}; outcome unknown, not repeated") from None
        if r.status != 200:
            raise ControlError(f"{path}: answered {r.status} {data[:80]!r}")

    @staticmethod
    def _xy(nx: float, ny: float) -> tuple[int, int]:
        return round(nx * 65535), round(ny * 65535)

    def down(self, nx: float, ny: float):
        x, y = self._xy(nx, ny)
        self.post("/touch", {"type": "contact", "x": x, "y": y})

    move = down

    def up(self, nx: float, ny: float):
        x, y = self._xy(nx, ny)
        self.post("/touch", {"type": "release", "x": x, "y": y})

    def button(self, name: str):
        self.post("/button", {"name": name})

    def warm_up(self):
        """serve-web opens its touch service on the first input (~0.7 s): a lone 'lift finger' at a corner
        asks for it and touches nothing (no finger is down)."""
        try:
            self.post("/touch", {"type": "release", "x": 0, "y": 0})
        except ControlError:
            pass

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class IndigoHID:
    name = "indigo"

    def __init__(self, loop: asyncio.AbstractEventLoop, indigo, closer=None):
        self.loop, self.indigo, self._closer = loop, indigo, closer

    @classmethod
    def open(cls, serial: Optional[str] = None, timeout: float = 15) -> "IndigoHID":
        """Own tunnel + Indigo service on a background event loop (~1 s)."""
        from pymobiledevice3.remote.core_device.hid_service import IndigoHIDService
        from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, name="phone-hid", daemon=True).start()

        async def go():
            tun = PreferredRsdTunnel(serial=serial)
            rsd = await tun.aopen()
            ind = IndigoHIDService(rsd)
            await ind.__aenter__()
            return tun, ind
        try:
            tun, ind = asyncio.run_coroutine_threadsafe(asyncio.wait_for(go(), timeout), loop).result(timeout + 1)
        except BaseException:
            loop.call_soon_threadsafe(loop.stop)
            raise

        async def close():
            for c in (ind.__aexit__(None, None, None), tun.aclose()):
                try:
                    await asyncio.wait_for(c, 5)
                except BaseException:  # noqa: BLE001
                    pass
        return cls(loop, ind, closer=close)

    def _run(self, coro, timeout: float = 5):
        try:
            return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)
        except Exception as e:  # noqa: BLE001
            raise ControlError(f"indigo: {type(e).__name__}; outcome unknown, not repeated") from None

    def _dig(self, nx: float, ny: float, ev: int):
        self._run(self.indigo.send_digitizer(nx, ny, ev))

    def down(self, nx: float, ny: float):
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_START
        self._dig(nx, ny, DIGITIZER_EVENT_START)

    def move(self, nx: float, ny: float):
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_POSITION
        self._dig(nx, ny, DIGITIZER_EVENT_POSITION)

    def up(self, nx: float, ny: float):
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_END
        self._dig(nx, ny, DIGITIZER_EVENT_END)

    def button(self, name: str):
        from pymobiledevice3.cli.developer.core_device import ButtonName
        from pymobiledevice3.remote.core_device.hid_service import HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP
        page, code, hold = ButtonName(name).usage()

        async def press():
            await self.indigo.send_button(page, code, HID_BUTTON_STATE_DOWN)
            await asyncio.sleep(max(hold, 0.05))
            await self.indigo.send_button(page, code, HID_BUTTON_STATE_UP)
        self._run(press())

    def warm_up(self):
        pass

    def close(self):
        if self._closer is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._closer(), self.loop).result(12)
            except Exception:  # noqa: BLE001
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._closer = None
