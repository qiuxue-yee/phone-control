"""Read-only: subscribe to one area of the iPad screen and print each change. No taps, no wake-up, no model,
nothing written to disk. Ctrl+C stops it; the stream is released (and stopped only if nobody else uses it).

    python examples/watch_region.py                       # area (100, 100, 400, 300), 30 s
    python examples/watch_region.py 640 150 1400 290 --secs 60 --slow 0.5

--slow S makes the handler take S seconds per change: changes that come meanwhile are not queued, only the
newest one is kept (RegionSample.seq jumps; stats() counts the replaced ones).
Works from any folder once the project is installed (install.ps1, or pip install -e <project>).
"""
import sys
import threading
import time

from phone_control import Device, FrameTimeout, RegionError


def main(argv):
    argv = list(argv)

    def opt(name, default):
        if name in argv:
            i = argv.index(name)
            v = float(argv[i + 1])
            del argv[i:i + 2]
            return v
        return default
    secs, slow = opt("--secs", 30.0), opt("--slow", 0.0)
    area = tuple(int(float(v)) for v in argv[:4]) if len(argv) >= 4 else (100, 100, 400, 300)

    t0 = time.perf_counter()
    with Device.connect(read_only=True) as ipad:
        f = ipad.latest()
        print(f"first frame after {time.perf_counter() - t0:.2f} s: #{f.seq} {f.size[0]}x{f.size[1]} {f.orientation}"
              f", area {area}", flush=True)
        watch = ipad.watch_region(area, timeout=5)
        threading.Timer(secs, watch.close).start()           # ends the loop below after SECS
        try:
            while True:
                try:
                    for s in watch:
                        print(f"  #{s.seq} epoch {s.epoch}: {s.image.size[0]}x{s.image.size[1]}, "
                              f"{(time.monotonic() - s.t_recv) * 1000:.0f} ms after it arrived", flush=True)
                        time.sleep(slow)
                    break
                except FrameTimeout as e:
                    print(f"  no change in the area for 5 s ({e.state['state']})", flush=True)
        except RegionError as e:
            print(f"  the area no longer fits the screen: {e}")
        except KeyboardInterrupt:
            print("stopped")
        finally:
            watch.close()
        w = watch.stats()
        print(f"delivered {w['delivered']}, replaced while busy {w['replaced']}, skipped upstream "
              f"{w['skipped_upstream']}, rebaselines {w['rebaselines']}; stream {ipad.stats()['frames']} frames")


if __name__ == "__main__":
    main(sys.argv[1:])
