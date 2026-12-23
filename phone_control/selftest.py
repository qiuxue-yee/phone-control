"""phone selftest — a short, read-only check that every part works. About a minute.

    phone selftest [--no-ai] [--device SERIAL]

Connection, screen names, live picture, open 设置 and tap 通用 (finds the green outline), OCR, home, and one
tiny DeepSeek answer (text only, under ¥0.001; --no-ai skips it). Changes no setting; ends on the home screen.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from phone_control.service import client as phone  # noqa: E402  (helpers: send, pick device, args)
from phone_control.agent import call_service as call  # noqa: E402

ROWS: list[tuple[bool, str, float]] = []


def step(what, fn):
    t = time.monotonic()
    try:
        ok, note = fn()
    except Exception as e:  # noqa: BLE001
        ok, note = False, f"{type(e).__name__}: {e}"
    secs = time.monotonic() - t
    ROWS.append((ok, what, secs))
    print(f"{'ok   ' if ok else 'fail '} {what} — {note} ({secs:.1f}s)", flush=True)
    return ok


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")
    args = list(argv)
    no_ai = phone._flag(args, "--no-ai")
    dev = phone._opt(args, "--device")

    def run(cmd, *a):
        r = call(cmd, list(a), dev)
        if not r.get("ok"):
            raise RuntimeError(r.get("error"))
        return r.get("result")

    t0 = time.monotonic()

    def connect():
        s = run("status")
        return bool(s.get("serial")), (f"{s.get('model', '')} iOS {s.get('ios', '')}, locked={s.get('locked')}, "
                                       f"eyes={s.get('eyes')}")
    if not step("连接 / connection", connect):
        print("没连上，先跑 phone doctor / not connected: run phone doctor"); return 1

    def names():
        n = len([ln for ln in str(run("screen")).splitlines() if ln.strip()])
        return n >= 3, f"{n} elements"
    step("读屏幕名字 / screen names", names)

    def picture():
        p = Path(str(run("shot")).strip())
        return p.exists() and p.stat().st_size > 10_000, str(p.name)
    step("实时画面 / live picture", picture)

    def settings():
        # 通用 page, then tap 关于本机: works on iPad (two columns) and iPhone (one column)
        run("url", "prefs:root=General")
        if "found" not in run("wait-name", "关于本机", "8"):
            return False, "关于本机 not seen"
        r = run("tap", "关于本机")
        ok = isinstance(r, dict) and "tapped" in r and "found" in run("wait-name", "--contains", "OS版本", "8")
        return ok, f"tap 关于本机 → {r}"
    step("打开设置并按名字点 / open Settings, tap by name", settings)

    def ocr():
        items = run("look")
        return len(items) >= 3, f"{len(items)} lines, e.g. {items[0]['text'] if items else ''!r}"
    step("识字 / OCR", ocr)

    def home():
        run("home")
        return True, "home screen"
    step("回主屏 / home", home)

    if not no_ai:
        def ai():
            from phone_control import deepseek
            r = deepseek.chat([{"role": "user", "content": 'Reply with the JSON object {"ok": true}.'}],
                              task="selftest-" + time.strftime("%Y%m%d"), kind="text", purpose="selftest",
                              max_tokens=50, effort=None)
            return bool(r.ok and r.json and r.json.get("ok")), f"{r.reason or 'ok'}, ¥{r.cny:.5f}"
        step("DeepSeek 回一句 / one answer", ai)

    bad = [w for ok, w, _ in ROWS if not ok]
    total = time.monotonic() - t0
    print(f"\n{len(ROWS) - len(bad)}/{len(ROWS)} 通过 / passed, {total:.0f}s")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
