"""phone — operate a USB-connected iPad / iPhone (iOS 27+) from this PC: read commands and hand them on.

The work lives in phone_control.service (one background service holds the device: tunnel, shared live stream,
RapidOCR) and phone_control (live frames for any Python program). `phone study ...` runs the learning layer.

Shell:  ./phone <command> [args]      (run `./phone help` for the list)
Python: from phone_control.service import Phone; async with Phone() as p: ...
"""
from __future__ import annotations

import logging
import os
import sys

from phone_control.service.base import ROOT, SERVICE_LOG, _flag, _opt, asyncio
from phone_control.service.client import (DEVICE_CLASSES, ServiceGone, StillRunning, _ensure_service, _print,  # noqa: F401
                                          _send, _stop_service, call, client_timeout, device_classes, devices_table,
                                          exit_gone, exit_still, finish, list_devices, pick_device, stop_services,
                                          switch_device)

HELP = """phone commands. NAME = exact accessibility name as `screen` shows it (文稿/文件夹 prefix optional).
 look at the device
  screen                       every element on screen, in order, exact names + states (已选择, switch 0/1)
  state NAME [--after X]       fresh state of one element
  wait-name NAME [SECONDS]     wait until NAME is on screen
  look [x1 y1 x2 y2] [--now]   OCR text + positions (fallback when `screen` lacks something); --now: no settle wait
  shot [--keep] [--still] [--region X1 Y1 X2 Y2]   screenshot with a 10x10 grid -> logs/shot.png (--keep: dated
                               copy; --still: wait for a still screen; --region: that part enlarged, finer grid)
  status [--all]               device, serial, iOS, locked?, orientation, live picture or screenshots (why);
                               --all: one line per device (same as `devices`)
 act by name (preferred: exact, scrolls into view, verifies the tap had an effect)
  tap NAME [--nth N] [--contains] [--after X] [--confirm]
  select NAME [NAME ...] [--after X]   in select mode: tap each until it says 已选择
  expand NAME [--after X]      tap the unlabeled button right after NAME on its row (folder arrow)
  back | home
 act by position / text (fallback)
  tap X Y [--confirm] | tap-text TEXT [N] [--confirm] | seek TEXT [X] | wait TEXT [S]
  long-press X Y | swipe X1 Y1 X2 Y2 | scroll up|down [X]
  drag X1 Y1 X2 Y2 [X3 Y3 ..] [--press S] [--hold S]   one finger through points; rest at the end (auto-scroll)
 keyboard and text
  type TEXT [--keys]           paste into the focused field   | clear | key COMBO (esc, enter, cmd+a ...)
  clipboard [TEXT]
 other channels (no screen)
  open NAME | apps | url URL [BUNDLE] | shortcut NAME [TEXT] | web [URL] [--js CODE] | web-close | storage [N]
  uninstall NAME --confirm     remove one app (exact name or bundle id); refused without --confirm
 hand a multi-step job to DeepSeek (deepseek-flash; key in .env)
  agent start CARD.json [--budget CNY]   background job from a task card (`phone agent help` shows the card);
                               DeepSeek sees the still live frame and acts by position; the program checks progress,
                               danger counts and the result on the PC (photo library, app list, GoodNotes)
  agent status | pause | resume | stop | dev | run CARD | check CARD
  agent start CARD --wait [--method NAME]   wait for the end; NAME: do a saved method first, locally
  method save JOB NAME [--param TEXT ..] | list | show NAME | rm NAME   saved methods from checked agent jobs
  live state | shot [BOX] | tap X Y | swipe .. | scroll .. | key .. | type .. | wait-change | still | watch | locate
                               live stream in screen pixels: ~1 ms to send a tap, no full-screen OCR, refuses taps
                               on a changed screen (`phone live help`; Python: `from phone_control import Device`)
 learning layer (same program as study.cmd)
  study start|status|stop|pause|resume|settings|dev|login|graded|replay|test   iPad circle -> ChatGPT (docs/使用说明.md)
 misc
  usage                        DeepSeek spending by day and task, the caps (¥2 picture task, ¥0.5 text, ¥10 a day)
  test [--quick]               every offline test (device layer, study) and the study video replay; --quick skips
                               the replay. No device, no key; exit 1 on any failure
  check [-q]                   the device layer's offline tests only (part of `test`)
  skills sync | check          the /phone and /study skills from skill/ into Claude and Codex; check: no drift
  release [--dry-run]          export the public copy, self-check it, add it to the public history as one commit (`release help`)
  run "CMD; CMD; ..."          several commands, stops at the first problem
  ax-off                       hide the green outline now (stop does it too)
  stop [--device X | --all]    stop the default device's service (or X's, or every one); others keep running
  devices                      one line per device: kind, name, end of serial, USB/wireless, locked, service,
                               live picture or screenshots (why), running job
  switch [iphone|ipad|SERIAL]  make that device the default for commands without --device (stops nothing)
  backup [--dry-run] [--verify [--rehash]] [--dest DIR --manifest CSV]
                               copy new DCIM photo files to the PC, read-only on the device (`phone backup help`)
 any command: --device iphone|ipad|SERIAL  pick the device (SERIAL: the whole serial or its last 4+ characters;
                               or set PHONE_DEVICE); without it, the only device, else the one `phone switch` chose
                               last. Each device has its own service and ports (logs/run/devices.json): two devices
                               work at the same time
 PHONE_AUTOWAKE=0              older commands then never press Home / swipe to wake a locked device
--confirm only after the user said yes in chat to that exact delete/pay/send/uninstall action.
"""


def run_tests(quick: bool = False) -> int:
    """`phone test`: the device layer's checks, study's tests and (unless QUICK) the annotated video replay."""
    import subprocess
    py = [sys.executable, "-X", "utf8"]
    steps = [("设备层 / device layer", py + [str(ROOT / "tests" / "offline" / "run_all.py"), "-q"])]
    video = ROOT / "tests" / "replay" / "UVMJ1794.MP4"
    study = py + [str(ROOT / "study" / "main.py"), "test"]
    if not quick and video.exists():
        study += ["--video", str(video)]
    steps.append(("study" + ("" if quick or not video.exists() else " + 回放 / replay"), study))
    steps.append(("技能 / skills", py + [str(ROOT / "phone.py"), "skills", "check"]))
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1"}
    bad = []
    for name, argv in steps:
        print(f"== {name}", flush=True)
        if subprocess.call(argv, cwd=ROOT, env=env) != 0:
            bad.append(name)
    print("全部通过 / all passed" if not bad else f"没通过 / failed: {', '.join(bad)}")
    return 1 if bad else 0


def main():
    args = sys.argv[1:]
    device = _opt(args, "--device") or os.environ.get("PHONE_DEVICE") or None
    wifi = _flag(args, "--wifi")                     # control over the paired Wi-Fi route, only when asked (5.1)
    if wifi:
        os.environ["PHONE_WIFI"] = "1"
    if args and args[0] == "serve":
        logf = open(_opt(args, "--log") or SERVICE_LOG, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = logf               # pythonw has no console: everything goes to the log
        import faulthandler
        faulthandler.enable(file=logf)
        logging.basicConfig(level=logging.WARNING, stream=logf, format="%(asctime)s %(name)s %(message)s")
        code = 0
        try:
            from phone_control.service.commands import serve
            asyncio.run(serve(device, wifi=wifi))
        except BaseException:  # noqa: BLE001
            import traceback
            print("ERROR: the service crashed:", flush=True)
            traceback.print_exc(); code = 1
        finally:
            logf.flush()
            os._exit(code)                 # background threads (stream reader, OCR) must not keep us alive
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if not args or args[0] in ("help", "-h", "--help"):
        print(HELP); return
    cmd, rest = args[0], args[1:]
    if cmd == "study":                               # the learning layer (study/main.py), same .venv
        import phonec
        sys.exit(phonec.study(rest))
    if cmd == "live" and rest[:1] in (["help"], ["-h"], ["--help"]):   # help needs no device
        from phone_control.cli import HELP as _live_help
        print(_live_help); return
    if cmd in ("doctor", "selftest") and rest[:1] in (["help"], ["-h"], ["--help"]):
        import importlib
        print(importlib.import_module(f"phone_control.{cmd}").__doc__.strip()); return
    if cmd == "stop":
        _print(stop_services(device, everything=_flag(rest, "--all"))); return
    if cmd == "usage":                               # the one DeepSeek ledger: by day and task, caps (no service)
        from phone_control.budget import Ledger
        _print(Ledger().summary()); return
    if cmd == "devices" or (cmd == "status" and "--all" in rest):
        print("\n".join(devices_table())); return
    if cmd == "switch":
        _print(switch_device(rest[0] if rest else None)); return
    if device and device.lower() in DEVICE_CLASSES and cmd in ("doctor", "selftest"):
        serial, msg = pick_device(device)            # these take a serial; service commands route themselves
        if msg:
            print("ERROR:", msg); sys.exit(2)
        device = serial
    if cmd == "backup":
        if rest and rest[0] in ("help", "-h", "--help"):
            from phone_control import backup as _bk
            sys.exit(_bk.main(rest, "", ""))
        serial, msg = pick_device(device)
        if msg:
            print("ERROR:", msg); sys.exit(2)
        from phone_control import backup as _bk
        sys.exit(_bk.main(rest, serial, device_classes([serial]).get(serial, "")))
    if cmd == "test":                                # everything offline: device layer, study, the replay
        sys.exit(run_tests(quick="--quick" in rest))
    if cmd == "agent":                               # DeepSeek task cards (phone_control.agent): no service here
        from phone_control.agent import cli as _agent
        sys.exit(_agent(rest + (["--device", device] if device and "--device" not in rest else [])))
    if cmd == "skills":                              # the /phone and /study skills: one source in skill/
        from phone_control.skills import cli as _skills
        sys.exit(_skills(rest))
    if cmd == "release":                             # the public copy: self-checked, one commit per release
        try:
            from phone_control.release import cli as _release
        except ImportError:
            print("phone release 只在私有仓库里有 / only in the private repository"); sys.exit(2)
        sys.exit(_release(rest))
    if cmd == "method":                              # saved methods (phone_control.method): local files only
        from phone_control.method import cli as _method
        sys.exit(_method(rest))
    if cmd in ("offline-check", "check"):
        import runpy
        sys.argv = [str(ROOT / "tests" / "offline" / "run_all.py")] + rest
        runpy.run_path(str(ROOT / "tests" / "offline" / "run_all.py"), run_name="__main__"); return
    if cmd in ("doctor", "selftest"):                # phone_control.doctor / .selftest, run as scripts
        import runpy
        sys.argv = [f"phone {cmd}"] + rest + (["--device", device] if device else [])
        runpy.run_module(f"phone_control.{cmd}", run_name="__main__", alter_sys=True); return
    try:
        resp = call(cmd, rest, device)
    except ServiceGone:
        exit_gone()
    except StillRunning:
        exit_still()
    if resp.get("fatal") and not resp.get("ok"):
        print("ERROR:", resp.get("error")); sys.exit(2)
    finish(resp)




if __name__ == "__main__":
    main()
