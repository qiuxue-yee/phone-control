"""Connection to one device: the shared live stream, the locked Indigo input, mount, tunnel, status."""
from __future__ import annotations

from .base import *  # noqa: F401,F403
from ..ocr import OCR


# ---------------------------------------------------------------------------- live frames
STREAM_RETRY_SECS = 30.0


def stream_reason(error: Optional[str]) -> str:
    """Why the live stream did not start, in words for `status` (from the StreamError kind in ERROR)."""
    e = (error or "").lower()
    for key, words in (("busy", "画面端口被别的程序占用 / port busy"), ("locked", "设备锁着 / locked"),
                       ("no_device", "没连上设备 / no device"), ("not_paired", "没有信任这台电脑 / not paired"),
                       ("mount_failed", "开发者映像没挂上 / no developer image"),
                       ("start_failed", "画面进程没起来（锁屏、被占用或拔了？） / stream process failed")):
        if key in e:
            return words
    return (error or "unknown")[:120]



class HostedDisplay:
    """Stream's 'server' for a display this process serves itself (Wi-Fi service): nothing to launch or stop."""
    wireless, owned, claim, proc = True, False, None, None

    def __init__(self, port: int):
        self.port = port

    def ensure(self, timeout: float = 30, launch: bool = True) -> str:
        from phone_control._server import port_open
        from phone_control.stream import StreamError
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if port_open(self.port):
                return "attached"
            time.sleep(0.1)
        raise StreamError("start_failed", "the service's own Wi-Fi display did not open its port")

    def release(self, count_self: bool = True) -> str:
        return "left running (served by the phone service)"


class FrameSource:
    """The service's handle on the shared live stream (phone_control.Stream): attaches to a running
    `display serve-web` or starts one, decodes in a background thread, and releases it without stopping other
    readers. Frames carry their own receive time, panel size and rotation (no orientation query per picture)."""

    def __init__(self, serial: Optional[str] = None, port: Optional[int] = None, wifi: bool = False):
        from phone_control.stream import Stream
        self.serial = serial
        # Wi-Fi: the picture is served inside this service, on its own tunnel (HostedDisplay); a second Wi-Fi
        # session (its own heartbeat) made the device drop the first one every ~9 s (12-20)
        self.stream = Stream(serial, port=port, server=HostedDisplay(port) if wifi else None)
        self.error: Optional[str] = None
        self.busy_until = 0.0       # set after each action: wait_still counts the screen as moving until then
        self._thread: Optional[threading.Thread] = None
        self._ok = False

    def launch(self):
        """Start attaching / launching in the background (returns at once; wait_ready() waits)."""
        def go():
            try:
                self.stream.start(timeout=30)
                self._ok = True
            except Exception as e:  # noqa: BLE001
                self.error = f"{type(e).__name__}: {e}"
        self._thread = threading.Thread(target=go, daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 35) -> bool:
        if self._thread is None:
            self.launch()
        self._thread.join(timeout)
        return self._ok and self.stream.latest() is not None

    def start(self, timeout: float = 30) -> bool:
        return self.wait_ready(timeout)

    @property
    def latest(self):
        f = self.stream.latest()
        return f._av if f is not None else None

    def frame(self):
        return self.stream.latest()

    @property
    def frame_count(self) -> int:
        return self.stream.seq

    def image(self, native_size: Optional[tuple[int, int]] = None):
        """Newest frame as a PIL image in the panel's native orientation (padding removed)."""
        return self.stream.latest().native_image()

    def stop(self) -> str:
        return self.stream.close()


class LockedIndigo:
    """The service's Indigo input with the device's cross-process input lock (phone_control.device.input_lock):
    held from a touch START to its END (a tap or a button press as a whole), so a gesture of this service never
    interleaves with one of an independent Python program on the same device. If the previous holder died in the
    middle of a gesture, a lift is sent first; nothing of it is replayed."""

    WIFI_MAX_PRESS = 1.5                   # 5.1: over Wi-Fi no finger stays down longer than this

    def __init__(self, raw, port: int, on_sent=lambda: None, wifi: bool = False):
        self._raw, self._port, self._lock, self._on_sent = raw, port, None, on_sent
        self.wifi = wifi
        self._lift_timer: Optional[asyncio.Task] = None

    async def _acquire(self, what: str):
        if self._lock is not None:
            return
        from phone_control.device import input_lock
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_END
        lock = input_lock(self._port)
        await asyncio.to_thread(lock.acquire, 30)
        self._lock = lock
        if lock.previous_state.startswith("busy"):
            log.warning("input: previous owner died mid-gesture (%s); lifting first", lock.previous_state[:40])
            await self._raw.send_digitizer(0.0, 0.0, DIGITIZER_EVENT_END)
        elif self.wifi:                        # over Wi-Fi a lift may have been lost on the way: lift before each press
            await self._raw.send_digitizer(0.0, 0.0, DIGITIZER_EVENT_END)
        lock.set_state(f"busy {what} pid={os.getpid()}")

    def _release(self, failed: bool = False):
        """Free the lock. After a failed send the state stays 'busy' (a finger may be down): the next holder, in
        this or another process, lifts first."""
        lock, self._lock = self._lock, None
        if lock is not None:
            try:
                if not failed:
                    lock.set_state("idle")
            finally:
                lock.release()

    async def _lift_later(self):
        """Over Wi-Fi: a press that has not ended after WIFI_MAX_PRESS is lifted here."""
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_END
        await asyncio.sleep(self.WIFI_MAX_PRESS)
        log.warning("input: a Wi-Fi press lasted %.1f s; lifting", self.WIFI_MAX_PRESS)
        self._lift_timer = None
        try:
            await self._raw.send_digitizer(0.0, 0.0, DIGITIZER_EVENT_END)
        finally:
            self._release()

    async def send_digitizer(self, x, y, ev):
        from pymobiledevice3.remote.core_device.hid_service import DIGITIZER_EVENT_START, DIGITIZER_EVENT_END
        if ev != DIGITIZER_EVENT_START and self.wifi and self._lock is None:
            return                              # the press was already lifted by the 1.5 s limit: send nothing more
        if ev == DIGITIZER_EVENT_START:
            await self._acquire("touch")
            if self.wifi:
                self._lift_timer = asyncio.ensure_future(self._lift_later())
        if ev == DIGITIZER_EVENT_END and self._lift_timer is not None:
            self._lift_timer.cancel()
            self._lift_timer = None
        try:
            await self._raw.send_digitizer(x, y, ev)
        except BaseException:
            self._release(failed=True)
            raise
        self._on_sent()
        if ev == DIGITIZER_EVENT_END:
            self._release()

    async def tap(self, nx, ny, hold: float = 0.05):
        if self.wifi:
            hold = min(hold, self.WIFI_MAX_PRESS)
        await self._acquire("tap")
        try:
            await self._raw.tap(nx, ny, hold=hold)
        except BaseException:
            self._release(failed=True)
            raise
        self._on_sent()
        self._release()

    async def send_button(self, page, code, state):
        from pymobiledevice3.remote.core_device.hid_service import HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP
        if state == HID_BUTTON_STATE_DOWN:
            await self._acquire("button")
        try:
            await self._raw.send_button(page, code, state)
        except BaseException:
            self._release(failed=True)
            raise
        self._on_sent()
        if state == HID_BUTTON_STATE_UP:
            self._release()

    def __getattr__(self, name):
        return getattr(self._raw, name)


# ---------------------------------------------------------------------------- device
class PhoneBase:
    """Connection and lifecycle of the one device object (see phone_control.service.Phone)."""
    wifi = False                         # a Wi-Fi service sets it in __init__ (plan 5.1)
    _display = None

    def __init__(self, serial: Optional[str] = None, stream: bool = True, stream_port: Optional[int] = None,
                 wifi: bool = False):
        from phone_control._server import stream_port as _stream_port
        self.serial = serial
        self.wifi = wifi                     # control over the paired Wi-Fi route (`phone --wifi`, plan 5.1)
        self.want_stream = stream
        self.stream_port = stream_port if stream_port is not None else _stream_port(serial)
        self.sent = 0                        # inputs delivered to the device (a failed command with none is safe to retry)
        self.eyes_reason: Optional[str] = None   # why the live stream is not in use (screenshots instead)
        self._stream_retry = None
        self._tunnel = self.rsd = self._indigo = self._indigo_raw = None
        self._display = None                 # Wi-Fi: the picture served on this service's own tunnel
        self.frames: Optional[FrameSource] = None
        self._ocr: Optional[OCR] = None          # RapidOCR: loaded on first use (~1 s)
        self.timings: dict[str, float] = {}
        self.udid: Optional[str] = serial
        self.orientation = "rot0"
        self.native_size = (0, 0)
        self.last_items: list[dict] = []
        self.info: dict = {}
        self._apps: Optional[dict[str, str]] = None
        self._ax = None                      # accessibility inspector session (axloc.AX), opened on first use
        self._live = None                    # phone_control.Device on the same stream (pixel gestures, `live`)
        self.live_ctx: dict = {}
        self.action_log = open(LOG_DIR / "actions.log", "a", encoding="utf-8")

    def _expect_change(self):
        """After any action: make the next look() wait until the screen has settled again."""
        if self.frames:
            self.frames.busy_until = time.monotonic() + 0.1

    def _log(self, what: str):
        self._expect_change()
        self.action_log.write(f"{time.strftime('%H:%M:%S')} {what}\n"); self.action_log.flush()

    # ---- lifecycle ---------------------------------------------------------
    async def __aenter__(self) -> "Phone":
        from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
        from pymobiledevice3.remote.core_device.hid_service import IndigoHIDService
        t0 = t = time.monotonic()

        def lap(name):
            nonlocal t
            now = time.monotonic(); self.timings[name] = round(now - t, 2); t = now
        if self.want_stream and not self.wifi:   # the stream helper takes ~4 s to start: launch it first, in parallel
            self.frames = FrameSource(self.serial, self.stream_port)
            self.frames.launch()
        if self.wifi:
            # the paired Wi-Fi route the study reader uses: no pairing, no trust change, nothing switched on here
            if not self.serial:
                raise RuntimeError("Wi-Fi control needs an explicit device (--device)")
            from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
            from phone_control._wireless import paired_provider
            self.mount_state = "not checked (Wi-Fi)"; lap("mount")
            self._tunnel = UserspaceRsdTunnel(serial=self.serial, autopair=False,
                                              provider_factory=lambda: paired_provider(self.serial))
        else:
            self.mount_state = await self.ensure_mounted(self.serial); lap("mount")      # 挂镜像
            self._tunnel = PreferredRsdTunnel(serial=self.serial)
        self.rsd = await self._tunnel.aopen(); lap("tunnel")                             # 连通道
        self._indigo_raw = IndigoHIDService(self.rsd)
        await self._indigo_raw.__aenter__()
        self._indigo = LockedIndigo(self._indigo_raw, self.stream_port, on_sent=self._count_sent, wifi=self.wifi)
        if self.wifi and self.want_stream:
            from phone_control._wireless import DisplayOnly
            self._display = asyncio.ensure_future(
                DisplayOnly(self.rsd, http_port=self.stream_port, audio_default_on=False).serve())
            self.frames = FrameSource(self.serial, self.stream_port, wifi=True)
            self.frames.launch()
        await self.refresh_orientation(); lap("hid")                                     # 准备点击
        if self.frames:
            if not await asyncio.to_thread(self.frames.wait_ready):
                # one more try after 3 s; then screenshots, with the reason, and a new try every 30 s
                log.warning("live stream did not start (%s); trying again in 3 s", self.frames.error)
                self.frames.stop()
                await asyncio.sleep(3)
                self.frames = FrameSource(self.serial, self.stream_port, wifi=self.wifi)
                if not await asyncio.to_thread(self.frames.wait_ready):
                    self.eyes_reason = stream_reason(self.frames.error)
                    log.warning("live stream unavailable (%s); using screenshots", self.frames.error)
                    self.frames.stop(); self.frames = None
            lap("stream")                                                                # 开画面
        if self.want_stream:
            self._stream_retry = asyncio.ensure_future(self._retry_stream())
        self.timings["total"] = round(time.monotonic() - t0, 2)
        return self

    def link_alive(self) -> bool:
        """The tunnel is up (a torn-down userspace tunnel drops its rsd)."""
        t = self._tunnel
        return t is not None and getattr(t, "rsd", None) is not None

    def _count_sent(self):
        self.sent += 1

    async def _retry_stream(self, every: float = STREAM_RETRY_SECS):
        """While on screenshots, try the live stream again every EVERY seconds; switch back when it works."""
        while True:
            await asyncio.sleep(every)
            if self.frames is not None:
                continue
            fs = FrameSource(self.serial, self.stream_port, wifi=self.wifi)
            try:
                ok = await asyncio.to_thread(fs.wait_ready)
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                self.frames, self.eyes_reason = fs, None
                log.warning("live stream is back; screenshots no longer used")
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} live stream is back", flush=True)
            else:
                self.eyes_reason = stream_reason(fs.error)
                await asyncio.to_thread(fs.stop)

    @property
    def eyes(self) -> str:
        return "live stream" if self.frames else f"screenshots ({self.eyes_reason or 'stream not started'})"

    @property
    def live(self):
        """phone_control.Device sharing this service's stream: gestures in visible pixels, no OCR."""
        if self._live is None:
            if not self.frames or self.frames.frame() is None:
                raise RuntimeError("no live stream (screenshots only); `live` needs the stream")
            from phone_control.device import Device
            from phone_control.hid import IndigoHID
            # the raw service: the live Device takes the input lock itself, for the whole gesture
            hid = IndigoHID(asyncio.get_running_loop(), self._indigo_raw) if self._indigo else None
            # gestures go over this service's own Indigo input (its loop is free while `live` runs in a thread)
            self._live = Device(self.frames.stream, read_only=False, own_stream=False, hid=hid)
            self._live._own_hid = False
            self._live.warm_up()
        return self._live

    async def get_ocr(self) -> OCR:
        """Start the OCR worker the first time text recognition is needed (~1 s). Concurrent callers share one."""
        if self._ocr is None:
            if getattr(self, "_ocr_lock", None) is None:
                self._ocr_lock = asyncio.Lock()
            async with self._ocr_lock:
                if self._ocr is None:
                    t = time.monotonic()
                    self._ocr = await asyncio.to_thread(OCR)
                    self.timings["ocr"] = round(time.monotonic() - t, 2)
        return self._ocr

    async def __aexit__(self, *exc):
        """Undo everything: green outline off, Safari window closed, stream/OCR/tunnel stopped (each time-limited)."""
        async def step(coro):
            try:
                await asyncio.wait_for(coro, 5)
            except BaseException:  # noqa: BLE001
                pass
        if getattr(self, "_stream_retry", None) is not None:
            self._stream_retry.cancel()
        if self._ax is not None:
            await step(self._ax.close())
        await step(self.web_close())
        if self._live is not None:
            try:
                self._live.close()           # its subscriptions and input connections first
            except Exception:  # noqa: BLE001
                pass
            self._live = None
        if self.frames:
            self.frames.stop()
        if getattr(self, "_display", None) is not None:
            self._display.cancel()
        if self._ocr:
            self._ocr.stop()
        if self._indigo:
            await step(self._indigo_raw.__aexit__(None, None, None))
        if self._tunnel:
            await step(self._tunnel.aclose())

    @staticmethod
    async def ensure_mounted(serial: Optional[str] = None) -> str:
        """Mount the Developer Disk Image if the device rebooted since last time."""
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService
        lockdown = await create_using_usbmux(serial=serial)
        async with MobileImageMounterService(lockdown=lockdown) as m:
            if await m.copy_devices():
                return "already mounted"
        proc = await asyncio.create_subprocess_exec(PY, "-m", "pymobiledevice3", "mounter", "auto-mount",
                                                    *(["--udid", serial] if serial else []),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                    stdin=asyncio.subprocess.DEVNULL, creationflags=NO_WINDOW)
        out, _ = await proc.communicate()
        return "mounted" if proc.returncode == 0 else f"mount failed: {out.decode(errors='replace')[-300:]}"

    async def refresh_orientation(self) -> str:
        from pymobiledevice3.remote.core_device.device_info import DeviceInfoService, select_display
        async with DeviceInfoService(self.rsd) as info:
            display = select_display(await info.get_display_info())
        self.orientation = display.get("currentOrientation", "rot0")
        return self.orientation

    async def is_locked(self) -> Optional[bool]:
        """SpringBoard's lock state (0.05 s, no screen reading). None if it cannot be read."""
        from pymobiledevice3.services.notification_proxy import RemoteNotificationProxyService
        try:
            async with RemoteNotificationProxyService(self.rsd) as s:
                return bool(await asyncio.wait_for(s.notify_get_state("com.apple.springboard.lockstate"), 5))
        except Exception:  # noqa: BLE001
            return None

    async def lockdown(self):
        """Where the device's services are asked for: USB lockdown, or for a Wi-Fi service its own open tunnel. Never a
        second Wi-Fi lockdown: the device keeps one heartbeat per computer, so a service started on a second one ends
        the first and with it the tunnel (12-22 iPhone: the link dropped after every `open`)."""
        if not self.wifi:
            from pymobiledevice3.lockdown import create_using_usbmux
            return await create_using_usbmux(serial=self.udid or self.serial)
        if self.rsd is None:
            raise ConnectionError("the Wi-Fi link to the device is closed")
        return self.rsd

    async def status(self) -> dict:
        lockdown = await self.lockdown()
        v = lockdown.all_values
        await self.refresh_orientation()
        return {"device": v.get("DeviceName"), "model": v.get("ProductType"), "ios": v.get("ProductVersion"),
                "serial": lockdown.udid, "locked": await self.is_locked(), "orientation": self.orientation,
                "eyes": self.eyes,
                "ocr": self._ocr.backend if self._ocr else "starts on first look", "startup_secs": self.timings}

