"""The one text recognizer: RapidOCR, in this process (no PowerShell worker). Used by the phone service, the live
danger check, the UI engine and study. Nothing leaves the machine.

    from phone_control.ocr import OCR
    items = OCR().read(pil_image)    # [{'text', 'x', 'y', 'w', 'h'}], centre and size as fractions of the image

Chosen over Windows OCR on 2026-12-19: on the 20 saved device screenshots (logs/shots) RapidOCR read Chinese
dates, times and names correctly where Windows OCR garbled them ("26 年 8 月 24 日上年 8 ： 51" for
"2026年8月24日上午8:51"); Windows OCR was faster (about 0.15 s against 0.5-0.9 s a full screen).
"""
from __future__ import annotations

import logging
import threading
from functools import lru_cache


@lru_cache(maxsize=1)
def engine():
    """The shared RapidOCR engine (loaded once per process, ~1 s)."""
    logging.disable(logging.INFO)
    try:
        from rapidocr import RapidOCR
        return RapidOCR(params={
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 3,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })
    finally:
        logging.disable(logging.NOTSET)


class OCR:
    """Text + positions of a PIL image. One call at a time per process (the engine is not thread-safe)."""

    backend = "rapidocr"
    _lock = threading.Lock()

    def __init__(self):
        engine()

    def read(self, img) -> list[dict]:
        """PIL image -> [{'text','x','y','w','h'}] with fractions of the image, top to bottom, left to right."""
        import numpy as np
        W, H = img.size
        with self._lock:
            r = engine()(np.array(img.convert("RGB")))
        out = []
        for box, txt in zip(r.boxes if r.boxes is not None else [], r.txts or []):
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            out.append({"text": txt, "x": round(sum(xs) / 4 / W, 4), "y": round(sum(ys) / 4 / H, 4),
                        "w": round((max(xs) - min(xs)) / W, 4), "h": round((max(ys) - min(ys)) / H, 4)})
        return sorted(out, key=lambda it: (round(it["y"], 2), it["x"]))

    def stop(self):
        """Nothing to stop (kept so callers can always call it)."""
