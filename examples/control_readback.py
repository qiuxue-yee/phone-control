"""Control and read back, the same code for any app: open it, find a scrollable area from the picture alone,
scroll it down and back up, go Home, and time when each result shows in the stream. Navigation only: nothing
is tapped inside the app, typed, selected, changed or sent.

    python examples/control_readback.py 设置
    python examples/control_readback.py Goodnotes

No app knowledge: it tries a few columns (right, left, middle) and keeps the first whose content follows the
finger. Whether it moved is judged from the pictures (phone_control.motion.scroll_shift: textured patches of the
column matched vertically): moved (with the distance), bounced (moved during the gesture, back at the end: the
edge of the list), still, or unclear (too little texture: no conclusion, no blind retry).
Run it from any folder once the package is installed (install.ps1, or pip install -e <project>).
"""
import sys
import time

from phone_control import Device, FrameTimeout
from phone_control.motion import scroll_shift


def show(label, a):
    if a.result_ms is not None:
        seen = f"{a.result_ms:.0f} ms"
    else:
        seen = f"not seen ({a.info.get('observe', {}).get('state')})"
    print(f"  {label:<12} via {a.via}: sent in {a.submit_ms:.1f} ms (gesture {a.gesture_ms:.0f} ms), "
          f"first visible change after {seen}")


def main(app: str):
    t0 = time.perf_counter()
    with Device.connect(read_only=False) as ipad:
        print(f"connected in {time.perf_counter() - t0:.2f} s ({ipad.stats()['how']} stream)")
        before = ipad.latest()
        W, H = before.size
        print(f"screen {W}x{H} {before.orientation}")
        t = time.monotonic()
        r = ipad.open_app(app)                       # CoreDevice launch (its tunnel opens on first use)
        try:
            f = ipad.wait_change(None, since=before, timeout=5)
            print(f"open {app}: {r} -> screen changed after {(f.t_recv - t) * 1000:.0f} ms")
        except FrameTimeout as e:
            print(f"open {app}: {r} -> no change seen ({e.state['state']}): it was already in front?")
        ipad.wait_still(timeout=5)                   # opening animation done (no fixed waits)

        found = None
        for cx in (0.66, 0.18, 0.5):                 # candidate columns, as shares of the width
            col = (int(W * (cx - 0.12)), int(H * 0.25), int(W * (cx + 0.12)), int(H * 0.88))
            at = (W * cx, H * 0.58)
            start = ipad.wait_still(timeout=4)
            a = ipad.scroll("down", 0.3, at=at, observe=col, timeout=1.5)
            end = ipad.wait_still(timeout=4)
            r = scroll_shift(start, end, col, during=a.after)
            if r["state"] != "moved":
                print(f"  column at {cx:.0%} width: {r['state']} ({r.get('why') or r})")
                continue
            show("scroll down", a)
            b = ipad.scroll("up", 0.3, at=at, observe=col, timeout=1.5)
            back = scroll_shift(end, ipad.wait_still(timeout=4), col, during=b.after)
            show("scroll up", b)
            print(f"  column at {cx:.0%} width: content moved {r['shift']} px up ({r['agree']:.0%} of the textured "
                  f"patches agree); scrolling back: {back['state']} {back.get('shift')} px")
            found = cx
            break
        if found is None:
            print("  nothing on this screen scrolled")
        ipad.wait_still(timeout=4)
        show("home", ipad.home(observe=True, timeout=2))
        ipad.wait_still(timeout=4)
        st = ipad.stats()
        print(f"stream: {st['frames']} frames, decode {st['decode_ms_median']} ms, resets {st['session_resets']}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "设置")
