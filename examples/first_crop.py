"""The shortest path to a picture: connect (read-only), crop one area, save it, release.

    python examples/first_crop.py                 # area (0, 0, 600, 400) -> first_crop.png in this folder
    python examples/first_crop.py 100 100 900 500 out.png
"""
import sys
import time

from phone_control import Device

argv = sys.argv[1:]
area = tuple(int(v) for v in argv[:4]) if len(argv) >= 4 else (0, 0, 600, 400)
out = argv[4] if len(argv) > 4 else "first_crop.png"
t0 = time.perf_counter()
with Device.connect(read_only=True) as ipad:
    f = ipad.latest()
    f.crop(area).save(out)
    print(f"{out}: {area} of a {f.size[0]}x{f.size[1]} {f.orientation} screen, frame #{f.seq}, "
          f"{time.perf_counter() - t0:.2f} s after start")
