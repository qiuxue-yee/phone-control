"""Enumerate routes without pairing, mounting images or enabling wireless."""
import asyncio
from pymobiledevice3 import usbmux
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService


def routes(devices):
    found = {}
    for d in devices:
        if d.serial and d.connection_type in ("USB", "Network"):
            found.setdefault(d.serial, set()).add(d.connection_type)
    return found


async def inspect_device(device, serial, family=None):
    if not device.paired or device.udid != serial:
        raise RuntimeError("请解锁指定设备并确认信任")
    if family and not (device.product_type or "").startswith(family):
        raise RuntimeError(f"请用数据线连接本次要使用的 {family}")
    if not await device.get_value(domain="com.apple.security.mac.amfi", key="DeveloperModeStatus"):
        raise RuntimeError("请在设备上检查开发者模式")
    async with MobileImageMounterService(lockdown=device) as service:
        return bool(await service.copy_devices())


def require_image(mounted):
    if not mounted:
        raise RuntimeError("请先用设备工具挂载开发者映像")


async def check(serial=None, *, require_usb=False, family=None):
    found = routes(await usbmux.list_devices())
    if serial is None:
        if len(found) != 1:
            raise RuntimeError("请只连接要使用的设备")
        serial = next(iter(found))
    options = found.get(serial, set())
    if not options:
        raise RuntimeError("请重新连接指定设备")
    route = "USB" if "USB" in options else "Network"
    async with await create_using_usbmux(serial=serial, connection_type=route, autopair=False) as ld:
        mounted = await inspect_device(ld, serial, family)
        if require_usb:
            if route != "USB":
                raise RuntimeError("无线画面尚未验证，请连接 USB")
            require_image(mounted)
            return serial
        allowed = None
        try:
            value = await ld.get_value(domain="com.apple.mobile.wireless_lockdown", key="EnableWifiConnections")
            if type(value) is bool:
                allowed = value
        except Exception:
            # Missing optional radio metadata must not turn USB into a failure.
            pass
        return {"route": route, "network": "Network" in options, "mounted": mounted, "wifi_allowed": allowed}


def check_connection(serial=None):
    return asyncio.run(asyncio.wait_for(check(serial), 8))


async def product_type(serial):
    """'iPad14,8' / 'iPhone18,1' over USB without pairing; '' when the device does not answer."""
    try:
        async with await create_using_usbmux(serial=serial, connection_type="USB", autopair=False) as ld:
            return str(ld.all_values.get("ProductType") or "")
    except Exception:
        return ""


async def select_device(family=None):
    # A single cable selects one device. Never fall back after a failed USB check.
    found = routes(await usbmux.list_devices())
    wired = [s for s, kinds in found.items() if "USB" in kinds]
    if wired and family and len(wired) > 1:
        # an iPhone plugged in next to the iPad: take the one of FAMILY (each device has its own stream port)
        wired = [s for s in wired if (await product_type(s)).startswith(family)]
        if not wired:
            raise RuntimeError(f"请用数据线连接本次要使用的 {family}")
    if wired:
        if len(wired) != 1:
            raise RuntimeError("请只连接本次要使用的设备")
        return await check(wired[0], require_usb=True, family=family)
    from pymobiledevice3.lockdown import get_mobdev2_lockdowns
    paired = {}
    async for _, device in get_mobdev2_lockdowns(only_paired=True, timeout=3):
        async with device:
            if device.paired and device.udid:
                if paired and device.udid not in paired:
                    raise RuntimeError("有多台已配对设备，请用 USB 指定本次设备")
                paired[device.udid] = await inspect_device(device, device.udid, family)
    if not paired:
        raise RuntimeError("请用 USB 连接指定设备并解锁")
    serial, mounted = paired.popitem()
    require_image(mounted)
    return serial


def ready_device(*, family=None):
    """One wired or uniquely paired reachable device. Never persist its ID."""
    try:
        return asyncio.run(asyncio.wait_for(select_device(family), 10))
    except RuntimeError:
        raise
    except ConnectionRefusedError:
        raise RuntimeError("请检查 Apple 移动设备服务是否运行") from None
    except Exception:
        raise RuntimeError("请连接 USB 并解锁指定设备") from None
