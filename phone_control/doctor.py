"""phone doctor — check everything `phone` needs, one line each: ok / fail + how to fix.

    phone doctor [--device SERIAL]

Read-only, except: it mounts the developer disk image if it is missing (needed after every reboot of the
device). Never prints the DeepSeek key.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[bool, str, str]] = []


def report(ok: bool, what: str, fix: str = "") -> bool:
    RESULTS.append((ok, what, fix))
    print(("ok    " if ok else "fail  ") + what + ("" if ok or not fix else f"\n      fix: {fix}"), flush=True)
    return ok


def check_python() -> bool:
    need = []
    req = ROOT / "requirements.txt"
    for ln in req.read_text(encoding="utf-8").splitlines() if req.exists() else []:
        ln = ln.split("#")[0].strip()
        if "==" in ln:
            need.append(ln.split("=="))
    missing, wrong = [], []
    from importlib import metadata
    for name, ver in need:
        try:
            have = metadata.version(name)
            if have != ver:
                wrong.append(f"{name} {have} (want {ver})")
        except metadata.PackageNotFoundError:
            missing.append(name)
    for mod in ("pymobiledevice3", "av", "numpy", "PIL", "psutil", "requests"):
        try:
            importlib.import_module(mod)
        except Exception as e:  # noqa: BLE001
            missing.append(f"{mod} ({type(e).__name__})")
    if missing:
        return report(False, f"Python {sys.version.split()[0]}: missing {', '.join(missing)}",
                      "run install.ps1 again (it installs everything into .venv)")
    return report(True, f"Python {sys.version.split()[0]}, packages installed"
                  + (f" (other versions: {', '.join(wrong)})" if wrong else ""))


async def check_device(wanted):
    from pymobiledevice3 import usbmux
    try:
        devs = await usbmux.list_devices()
    except Exception as e:  # noqa: BLE001
        report(False, f"USB driver (Apple Devices) not reachable: {type(e).__name__}",
               "install 「Apple 设备」(Apple Devices) from the Microsoft Store, open it once, then replug")
        return None
    report(True, "USB driver (Apple Devices) running")
    serials = []
    for d in devs:
        if d.serial not in serials:
            serials.append(d.serial)
    if wanted:
        serials = [s for s in serials if s.replace("-", "").lower() == wanted.replace("-", "").lower()]
    if not serials:
        report(False, "no iPad / iPhone found" + (f" with serial {wanted}" if wanted else ""),
               "plug it in with a data cable (not charge-only) and unlock it")
        return None
    if len(serials) > 1:
        report(False, f"{len(serials)} devices plugged in: {', '.join(serials)}",
               "add --device SERIAL to every command (or set PHONE_DEVICE)")
        return None
    serial = serials[0]
    report(True, f"device plugged in ({serial})")

    from pymobiledevice3.lockdown import create_using_usbmux
    try:
        lockdown = await create_using_usbmux(serial=serial, autopair=False)
        if not lockdown.paired:
            raise RuntimeError("not paired")
        name = lockdown.all_values.get("DeviceName", "")
        ver = lockdown.all_values.get("ProductVersion", "")
        report(True, f"trusted (信任) — {name}, iOS/iPadOS {ver}")
    except Exception as e:  # noqa: BLE001
        report(False, f"this PC is not trusted yet ({type(e).__name__})",
               "unlock the device; when it asks 「要信任此电脑吗？」 tap 信任 and enter the passcode; then run doctor again")
        return None

    try:
        dev_mode = await lockdown.get_value(domain="com.apple.security.mac.amfi", key="DeveloperModeStatus")
    except Exception:  # noqa: BLE001
        dev_mode = None
    if dev_mode is False:
        report(False, "开发者模式 (Developer Mode) is off",
               "on the device: 设置 → 隐私与安全性 → 开发者模式 → on, restart, confirm 打开")
        return serial
    report(True, "开发者模式 (Developer Mode) on" if dev_mode else "开发者模式: could not read (assuming on)")

    from phone_control.service import Phone
    try:
        r = await Phone.ensure_mounted(serial)
        report(not r.startswith("mount failed"), f"developer disk image: {r}",
               "check the internet connection (the image is downloaded once), unlock the device, run doctor again")
    except Exception as e:  # noqa: BLE001
        report(False, f"developer disk image: {type(e).__name__}: {e}", "unlock the device and run doctor again")

    try:
        from pymobiledevice3.services.webinspector import WebinspectorService
        insp = WebinspectorService(lockdown=lockdown)
        await asyncio.wait_for(insp.connect(), 8)
        state = insp.state or ""
        await insp.close()
        report(True, "Safari 网页检查器 (Web Inspector) on")
        report("NotAvailable" not in state, "Safari 远程自动化 (Remote Automation) "
               + ("off" if "NotAvailable" in state else "on"),
               "设置 → App → Safari浏览器 → 高级 → 远程自动化 → on (only `phone web` needs it)")
    except Exception as e:  # noqa: BLE001
        report(False, f"Safari 网页检查器 (Web Inspector) off or not answering ({type(e).__name__})",
               "设置 → App → Safari浏览器 → 高级 → 网页检查器 → on (only `phone web` needs it)")
    return serial


def check_deepseek() -> None:
    from phone_control.budget import read_key
    API = "https://api.deepseek.com"
    key = read_key()
    if not key:
        report(False, "DeepSeek key missing (only `phone agent` needs it)",
               "create phone-control/.env with one line: DEEPSEEK_API_KEY=sk-...  (key from platform.deepseek.com)")
        return
    report(True, "DeepSeek key found in .env")
    try:
        import requests
        r = requests.get(f"{API}/user/balance", headers={"Authorization": f"Bearer {key}"}, timeout=15)
        data = r.json()
        if r.status_code == 401:
            report(False, "DeepSeek key rejected (401)", "make a new key on platform.deepseek.com and put it in .env")
            return
        infos = data.get("balance_infos") or [{}]
        bal = ", ".join(f"{i.get('total_balance')} {i.get('currency')}" for i in infos)
        report(bool(data.get("is_available")), f"DeepSeek balance: {bal}", "top up on platform.deepseek.com")
    except Exception as e:  # noqa: BLE001
        report(False, f"DeepSeek not reachable: {type(e).__name__}", "check the internet connection")


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")
    from phone_control.service import client as phone
    args = list(argv)
    wanted = phone._opt(args, "--device")
    check_python()
    asyncio.run(check_device(wanted))
    check_deepseek()
    bad = [w for ok, w, _ in RESULTS if not ok]
    print(("\n全部正常 / all good" if not bad else f"\n{len(bad)} 项要处理 / {len(bad)} to fix"))
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "logs" / "doctor.json").write_text(json.dumps(
        [{"ok": ok, "what": w, "fix": f} for ok, w, f in RESULTS], ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
