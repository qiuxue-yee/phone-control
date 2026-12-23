"""Read-only display stream over an explicitly selected paired Wi-Fi device."""
import argparse
import asyncio
import logging

from pymobiledevice3.lockdown import get_mobdev2_lockdowns
from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy
from pymobiledevice3.remote.userspace_tunnel import TunnelProvider, UserspaceRsdTunnel


async def paired_provider(serial):
    async for _, device in get_mobdev2_lockdowns(udid=serial, only_paired=True, timeout=4):
        try:
            if not device.paired or device.udid != serial:
                raise RuntimeError("identity")
            return TunnelProvider(await CoreDeviceTunnelProxy.create(device), device)
        except BaseException:
            await device.close()
            raise
    raise RuntimeError("no paired wireless route")


class DisplayOnly(ScreenStreamServer):
    async def _keep_awake_loop(self):
        # Never prevent automatic locking.
        return

    async def _serve_connection(self, reader, writer):
        # Forward a fixed read request only. Do not expose HID or clipboard routes.
        line = await asyncio.wait_for(reader.readline(), 3)
        if line not in (b"GET /codec HTTP/1.1\r\n", b"GET /stream.bin HTTP/1.1\r\n"):
            return
        host = False
        while True:
            header = await asyncio.wait_for(reader.readline(), 3)
            if not header:
                return
            if header == b"\r\n":
                break
            if header == b"Host: localhost\r\n" and not host:
                host = True
            elif header != b"Connection: close\r\n":
                return
        if not host:
            return
        request = asyncio.StreamReader()
        request.feed_data(line + b"Host: localhost\r\nConnection: close\r\n\r\n")
        await super()._serve_connection(request, writer)


async def wired(serial):
    from pymobiledevice3 import usbmux
    return any(d.serial == serial and d.connection_type == "USB" for d in await usbmux.list_devices())


async def usb_provider(serial):
    from pymobiledevice3.lockdown import create_using_usbmux
    device = await create_using_usbmux(serial=serial, connection_type="USB", autopair=False)
    try:
        if not device.paired or device.udid != serial:
            raise RuntimeError("identity")
        return TunnelProvider(await CoreDeviceTunnelProxy.create(device), device)
    except BaseException:
        await device.close()
        raise


async def stream(serial, port, usb):
    factory = usb_provider if usb else paired_provider
    async with UserspaceRsdTunnel(serial=serial, autopair=False,
                                   provider_factory=lambda: factory(serial)) as rsd:
        if rsd.udid != serial:
            raise RuntimeError("wrong device")
        await DisplayOnly(rsd, http_port=port, audio_default_on=False).serve()


async def serve(serial, port, auto, every=3.0):
    """AUTO: USB while the cable is in, else Wi-Fi; when that changes this process ends (Stream starts the next one,
    on the other route). Watched from the start: 12-20 a Wi-Fi tunnel that was still opening was never checked, so
    study stayed on a Wi-Fi reader with no frames after the cable was back."""
    usb = auto and await wired(serial)
    task = asyncio.create_task(stream(serial, port, usb))
    if not auto:
        return await task
    try:
        while not task.done():
            await asyncio.wait([task], timeout=every)
            if task.done():
                break
            try:
                now = await wired(serial)
            except Exception:  # noqa: BLE001  (usbmux hiccup: look again next time)
                continue
            if now != usb:
                return                   # end this transport; Stream owns the serialized restart and new epoch
        await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--udid", required=True)
    p.add_argument("--http-port", type=int, required=True)
    p.add_argument("--auto", action="store_true")
    args = p.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(serve(args.udid, args.http_port, args.auto))
    except Exception as e:
        raise SystemExit(type(e).__name__) from None
