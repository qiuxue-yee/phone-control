"""One decoded screen frame and the coordinate rules shared by reading and control.

Pixel coordinates are those of the visible picture (`Frame.size`, the screen as a person sees it, already
turned upright): origin top-left, a box (left, top, right, bottom) includes left/top and excludes right/bottom.
`to_device` maps a visible pixel to the device's touch space (0..1 in the panel's native orientation).
"""
from __future__ import annotations

import time
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Optional

Box = tuple[int, int, int, int]


def _norm_rot(deg: int) -> int:
    return int(deg) % 360


@dataclass(eq=False)
class Frame:
    seq: int                       # 1, 2, 3 ... per Stream; a gap means frames were skipped (decoded, not delivered)
    t_recv: float                  # time.monotonic() when its bytes were fully received on this PC
    t_decoded: float               # time.monotonic() when it was decoded
    wall: float                    # time.time() at receipt
    key: bool                      # a keyframe (the encoder also sends one every ~10 s on a still screen)
    rotation: int                  # clockwise degrees applied to the native picture to make it upright
    display: tuple[int, int]       # native panel size in pixels (w, h)
    source: str = "stream"         # "stream" or "screenshot" (single capture fallback)
    fresh: bool = True             # False: decoded from serve-web's cached keyframe right after connecting, which
                                   # can show the screen as it was seconds (or minutes) ago
    epoch: int = 0                 # which connection of its stream it came from (a reconnect starts a new one)
    origin: int = 0                # which Stream decoded it (0: not from a stream)
    _av: object = field(default=None, repr=False)
    _pil_native: object = field(default=None, repr=False)
    _img: object = field(default=None, repr=False)
    _arr: object = field(default=None, repr=False)
    _content: Optional[tuple[int, int]] = field(default=None, repr=False)
    _y: object = field(default=None, repr=False)          # a reference frame's own luma plane (see reference())
    _ref: object = field(default=None, repr=False)        # the reference made from this frame (shared)
    _degraded: Optional[bool] = field(default=None, repr=False)

    @classmethod
    def from_image(cls, img, source: str = "image") -> "Frame":
        """Wrap an upright PIL image (a saved screenshot, a synthetic test picture) as a Frame, so crop(), luma()
        and vision.locate() work on it. It cannot be tapped (source is not 'stream')."""
        import time
        img = img.convert("RGB")
        now = time.monotonic()
        f = cls(seq=0, t_recv=now, t_decoded=now, wall=time.time(), key=True, rotation=0, display=img.size,
                source=source)
        f._img = f._pil_native = img
        f._content = img.size
        return f

    # ---- geometry -------------------------------------------------------------------------------------------
    @property
    def size(self) -> tuple[int, int]:
        """Visible (w, h): the panel size turned by `rotation`."""
        w, h = self.display
        return (h, w) if self.rotation in (90, 270) else (w, h)

    @property
    def orientation(self) -> str:
        w, h = self.size
        return "landscape" if w > h else "portrait"

    @property
    def age(self) -> float:
        return time.monotonic() - self.t_recv

    def to_device(self, x: float, y: float) -> tuple[float, float]:
        """Visible pixel -> native touch space (0..1, 0..1). Pixel centres: (x + 0.5) / w."""
        W, H = self.size
        u, v = (x + 0.5) / W, (y + 0.5) / H
        r = self.rotation
        if r == 0:
            nx, ny = u, v
        elif r == 90:                  # native turned clockwise to show it
            nx, ny = v, 1 - u
        elif r == 180:
            nx, ny = 1 - u, 1 - v
        else:                          # 270: native turned counter-clockwise
            nx, ny = 1 - v, u
        return min(max(nx, 0.0), 1.0), min(max(ny, 0.0), 1.0)

    def from_device(self, nx: float, ny: float) -> tuple[int, int]:
        """Native touch space -> visible pixel (inverse of to_device)."""
        W, H = self.size
        r = self.rotation
        if r == 0:
            u, v = nx, ny
        elif r == 90:
            u, v = 1 - ny, nx
        elif r == 180:
            u, v = 1 - nx, 1 - ny
        else:
            u, v = ny, 1 - nx
        return int(u * W), int(v * H)

    def check_box(self, box: Box) -> Box:
        l, t, r, b = (int(round(v)) for v in box)
        W, H = self.size
        if not (0 <= l < r <= W and 0 <= t < b <= H):
            raise ValueError(f"box {box} is outside the visible picture {W}x{H}")
        return l, t, r, b

    def _native_box(self, box: Box) -> Box:
        """Visible box -> the same pixels in the native (unrotated) panel picture."""
        l, t, r, b = box
        Wn, Hn = self.display
        rot = self.rotation
        if rot == 0:
            return l, t, r, b
        if rot == 90:                  # visible (x, y) <- native (y, Hn - 1 - x)
            return t, Hn - r, b, Hn - l
        if rot == 180:
            return Wn - r, Hn - b, Wn - l, Hn - t
        return Wn - b, l, Wn - t, r    # 270: visible (x, y) <- native (Wn - 1 - y, x)

    # ---- pixels ---------------------------------------------------------------------------------------------
    def _content_rect(self) -> tuple[int, int]:
        """(w, h) of the coded picture that holds the screen: the encoder pads to multiples of 16 and, under fast
        motion, shrinks the screen into the top-left corner with flat grey around it (see `degraded`)."""
        if self._content is None:
            self._need_picture()
            fw, fh = self._av.width, self._av.height
            dw, dh = self.display
            scale = min(1.0, fw / dw) if dw else 1.0
            cw, ch = min(fw, round(dw * scale)), min(fh, round(dh * scale))
            try:
                cw2, ch2 = _collapse(self._av, fw, fh)
                if cw2:
                    cw, ch = min(cw, cw2), min(ch, ch2)
            except Exception:  # noqa: BLE001
                pass
            self._content = (cw, ch)
        return self._content

    @property
    def degraded(self) -> bool:
        """True while the device sends the screen at reduced resolution (fast motion); pictures are stretched
        back to full size, so coordinates still hold, but details are soft."""
        if self._degraded is not None:
            return self._degraded
        if self.source != "stream" or self._av is None:
            return False
        cw, ch = self._content_rect()
        dw, dh = self.display
        scale = min(1.0, self._av.width / dw) if dw else 1.0
        self._degraded = cw < round(dw * scale) * 0.92 or ch < round(dh * scale) * 0.92
        return self._degraded

    @property
    def is_reference(self) -> bool:
        """A light copy made by reference(): geometry and luma only (crop / image are not available)."""
        return self._y is not None and self._av is None

    def reference(self) -> "Frame":
        """A light copy of this frame for later checks (`tap(frame=...)`, `luma`, `changed`): the same metadata and
        a private, read-only, contiguous copy of the luma plane (the screen area only, ~4 MB for an iPad), without
        the decoded picture, its RGB array or PIL image. Made once per frame and shared by every caller; the
        original frame is left as it is (nothing is released)."""
        if self._ref is not None:
            return self._ref
        if self.source != "stream" or self._av is None or _yuv_planes(self._av) is None:
            self._ref = self                         # image / screenshot frames: nothing to drop
            return self
        import numpy as np
        cw, ch = self._content_rect()
        y = np.array(_yuv_planes(self._av)[0][:ch, :cw], dtype=np.uint8, order="C", copy=True)
        y.flags.writeable = False
        ref = Frame(seq=self.seq, t_recv=self.t_recv, t_decoded=self.t_decoded, wall=self.wall, key=self.key,
                    rotation=self.rotation, display=self.display, source=self.source, fresh=self.fresh,
                    epoch=self.epoch, origin=self.origin)
        ref._y, ref._content, ref._degraded = y, (cw, ch), self.degraded
        ref._ref = ref
        self._ref = ref
        return ref

    def _need_picture(self):
        if self._av is None and self._pil_native is None:
            raise ValueError(f"frame {self.seq} holds no picture (a reference keeps luma only, or it was "
                             f"released); crop from the original frame")

    def _native_array(self):
        """RGB numpy array (h, w, 3) in the panel's native orientation, panel size, padding removed."""
        self._need_picture()
        if self._av.format.name == "nv12":
            # GPU decoder output: the same conversion as crop() (YCbCr with the frame's range), whole picture
            Y, U, V = _yuv_planes(self._av)
            import numpy as np
            from PIL import Image
            u = U.repeat(2, 0).repeat(2, 1)[:Y.shape[0], :Y.shape[1]]
            v = V.repeat(2, 0).repeat(2, 1)[:Y.shape[0], :Y.shape[1]]
            y = Y
            if _limited_range(self._av):
                y = np.clip((y.astype(np.float32) - 16) * (255 / 219), 0, 255).astype(np.uint8)
                u = np.clip((u.astype(np.float32) - 128) * (255 / 224) + 128, 0, 255).astype(np.uint8)
                v = np.clip((v.astype(np.float32) - 128) * (255 / 224) + 128, 0, 255).astype(np.uint8)
            arr = np.asarray(Image.fromarray(np.dstack([y, u, v]), "YCbCr").convert("RGB"))
        else:
            arr = self._av.to_ndarray(format="rgb24")
        cw, ch = self._content_rect()
        arr = arr[:ch, :cw]
        if (cw, ch) != tuple(self.display):
            cv2 = _cv2()
            if cv2 is not None:
                arr = cv2.resize(arr, tuple(self.display), interpolation=cv2.INTER_LINEAR)
            else:
                from PIL import Image
                import numpy as np
                arr = np.asarray(Image.fromarray(arr).resize(self.display, Image.BILINEAR))
        return arr

    def native_image(self):
        """PIL RGB picture in the panel's native orientation, panel size (padding removed)."""
        if self._pil_native is None:
            from PIL import Image
            self._pil_native = Image.fromarray(self._native_array())
        return self._pil_native

    def array(self):
        """The visible picture as a numpy RGB array (h, w, 3), upright. Shares memory with `image()`."""
        if self._arr is None:
            import numpy as np
            arr = self._native_array()
            cv2 = _cv2()
            if self.rotation and cv2 is not None:
                arr = cv2.rotate(arr, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                                       270: cv2.ROTATE_90_COUNTERCLOCKWISE}[self.rotation])
            elif self.rotation:
                arr = np.rot90(arr, k={90: -1, 180: 2, 270: 1}[self.rotation])
            self._arr = np.ascontiguousarray(arr)
        return self._arr

    def image(self):
        """PIL RGB picture as the screen is seen (upright), `size` pixels. Cached per frame (read-only buffer:
        PIL copies it on the first change)."""
        if self._img is None:
            from PIL import Image
            arr = self.array()
            self._img = Image.frombuffer("RGB", (arr.shape[1], arr.shape[0]), arr, "raw", "RGB", 0, 1)
        return self._img

    def crop(self, box: Box):
        """PIL RGB crop of the visible picture. Does not convert the whole frame when a full picture is not yet
        cached: crops natively, then turns only the crop."""
        box = self.check_box(box)
        if self._img is not None:
            return self._img.crop(box)
        self._need_picture()
        from PIL import Image
        nb = self._native_box(box)
        if (box == (0, 0, *self.size) and self._av is not None
                and self._pil_native is None and self._content_rect() == self.display
                and not any(n % 2 for n in self.display) and self.display[0]*self.display[1] >= 400000):
            planes = _yuv_planes(self._av)
            if planes is not None and _color_tables() is not None:
                return _full_crop(planes, self.display, self.rotation, _limited_range(self._av))
        part = self.native_image().crop(nb) if self._pil_native is not None else self._native_crop(nb)
        op = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
              270: Image.Transpose.ROTATE_90}.get(self.rotation)
        return part.transpose(op) if op is not None else part

    def _native_crop(self, nb: Box):
        """Convert only the needed part of the YUV picture to RGB."""
        from PIL import Image
        l, t, r, b = nb
        cw, ch = self._content_rect()
        dw, dh = self.display
        sx, sy = cw / dw, ch / dh
        if abs(sx - 1) > 1e-6 or abs(sy - 1) > 1e-6:     # scaled or degraded: take the simple path
            return self.native_image().crop(nb)
        planes = _yuv_planes(self._av)
        if planes is None:
            return self.native_image().crop(nb)
        Y, U, V = planes
        l2, t2 = l & ~1, t & ~1                          # chroma is half resolution: align to even pixels
        r2, b2 = min(r + (r & 1), Y.shape[1]), min(b + (b & 1), Y.shape[0])
        y = Y[t2:b2, l2:r2]
        u = U[t2 // 2:(b2 + 1) // 2, l2 // 2:(r2 + 1) // 2].repeat(2, 0).repeat(2, 1)[:y.shape[0], :y.shape[1]]
        v = V[t2 // 2:(b2 + 1) // 2, l2 // 2:(r2 + 1) // 2].repeat(2, 0).repeat(2, 1)[:y.shape[0], :y.shape[1]]
        import numpy as np
        if _limited_range(self._av):                    # limited (TV) range -> the full range PIL expects
            y = np.clip((y.astype(np.float32) - 16) * (255 / 219), 0, 255).astype(np.uint8)
            u = np.clip((u.astype(np.float32) - 128) * (255 / 224) + 128, 0, 255).astype(np.uint8)
            v = np.clip((v.astype(np.float32) - 128) * (255 / 224) + 128, 0, 255).astype(np.uint8)
        ycc = np.dstack([y, u, v])                       # yuvj420p (what the device sends) is full range
        img = Image.fromarray(ycc, "YCbCr").convert("RGB")
        return img.crop((l - l2, t - t2, l - l2 + (r - l), t - t2 + (b - t)))

    def luma(self, box: Optional[Box] = None, block: int = 8):
        """Small grey thumbnail (numpy int16) of BOX (visible pixels; whole screen if None): block means of the
        luma plane, read without colour conversion. For change checks. Works on reference() copies too."""
        import numpy as np
        Y = self._y
        if Y is None and self.source == "stream":
            planes = _yuv_planes(self._av)
            Y = planes[0] if planes is not None else None
        if Y is None:
            g = np.asarray((self.crop(box) if box else self.image()).convert("L"), dtype=np.int16)
            h, w = g.shape[0] // block * block, g.shape[1] // block * block
            if h and w and block > 1:
                g = g[:h, :w].reshape(h // block, block, w // block, block).mean(axis=(1, 3)).astype(np.int16)
            return g
        box = self.check_box(box) if box else (0, 0, *self.size)
        return _luma_of(Y, self._content_rect(), self.display, self.rotation, self._native_box(box), box, block)

    def release(self):
        """Drop the decoded picture (the frame keeps its metadata). Only for frames nobody else holds: a frame
        handed out by a Stream may be in use by other callers; keep `reference()` instead."""
        self._av = None
        self._pil_native = self._img = self._arr = None


_CV2 = False


def _cv2():
    """OpenCV if installed (much faster turning and resizing), else None."""
    global _CV2
    if _CV2 is False:
        try:
            import cv2
            _CV2 = cv2
        except ImportError:
            _CV2 = None
    return _CV2


@lru_cache(maxsize=1)
def _color_tables():
    """Pillow adds a signed RGB offset for each Cb/Cr pair and clamps it.
    At Y=0 we get its positive part, at Y=255 its negative part plus 255.
    Use Pillow itself to retain its exact rounding, including at saturation.
    """
    cv = _cv2()
    if cv is None:
        return None
    import numpy as np
    from PIL import Image
    pairs = np.arange(65536, dtype=np.uint16)
    try:
        cv.LUT(pairs[:1], pairs.view(np.int16))
    except cv.error:  # Older builds only implement 8-bit LUT indices.
        return None
    u, v = cv.split(pairs.view(np.uint8).reshape(256, 256, 2))

    def rgb(y):
        pixels = cv.merge((np.full_like(u, y), u, v))
        return np.asarray(Image.fromarray(pixels, "YCbCr").convert("RGB"), dtype=np.int16)

    offsets = cv.split(rgb(0) + rgb(255) - 255)
    x = np.arange(256, dtype=np.float32)
    luma = np.clip((x - 16) * (255 / 219), 0, 255).astype(np.uint8)
    chroma = np.clip((x - 128) * (255 / 224) + 128, 0, 255).astype(np.uint8)
    return offsets, luma, chroma


def _full_crop(planes, display, rotation, limited):
    """Turn the half-resolution chroma before expansion. No decoder buffers escape."""
    import numpy as np
    from PIL import Image
    cv = _cv2()
    offsets, luma, chroma = _color_tables()
    w, h = display
    y, u, v = planes
    y, u, v = y[:h, :w], u[:h//2, :w//2], v[:h//2, :w//2]
    if limited:
        y, u, v = cv.LUT(y, luma), cv.LUT(u, chroma), cv.LUT(v, chroma)
    uv = cv.merge((u, v)).view(np.uint16).reshape(u.shape)
    if rotation:
        op = {90: cv.ROTATE_90_CLOCKWISE, 180: cv.ROTATE_180, 270: cv.ROTATE_90_COUNTERCLOCKWISE}
        y, uv = cv.rotate(y, op[rotation]), cv.rotate(uv, op[rotation])

    def channel(delta):
        d = cv.resize(cv.LUT(uv, delta.reshape(-1)), y.shape[::-1], interpolation=cv.INTER_NEAREST)
        return cv.add(y, d, dtype=cv.CV_8U)
    return Image.fromarray(cv.merge([channel(d) for d in offsets]))


def _luma_of(Y, content: tuple[int, int], display, rotation: int, nbox: Box, box: Box, block: int):
    """The thumbnail rule shared by frames and their references: native box NBOX of plane Y (scaled from the panel
    size to the coded content size), resized to the visible box's size / BLOCK, then turned upright."""
    import numpy as np
    l, t, r, b = nbox
    cw, ch = content
    dw, dh = display
    sx, sy = cw / dw, ch / dh
    g = Y[int(t * sy):max(int(t * sy) + 1, int(b * sy)), int(l * sx):max(int(l * sx) + 1, int(r * sx))]
    # thumbnail size from the visible box, so degraded (shrunk) frames give the same shape
    ow, oh = max(1, (r - l) // block), max(1, (b - t) // block)
    cv2 = _cv2()
    if cv2 is not None:
        g = cv2.resize(g, (ow, oh), interpolation=cv2.INTER_AREA).astype(np.int16)
    else:
        ys = np.linspace(0, g.shape[0] - 1, oh).astype(int)
        xs = np.linspace(0, g.shape[1] - 1, ow).astype(int)
        g = g[ys][:, xs].astype(np.int16)
    if rotation:
        g = np.rot90(g, k={90: -1, 180: 2, 270: 1}[rotation])
    return g


def diff_score(a, b, threshold: int = 18) -> float:
    """Share (0..1) of thumbnail cells that differ by more than THRESHOLD grey levels. Shapes must match."""
    import numpy as np
    if a.shape != b.shape:
        h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1])
        a, b = a[:h, :w], b[:h, :w]
    if a.size == 0:
        return 0.0
    return float((np.abs(a - b) > threshold).sum()) / a.size


def _limited_range(av_frame) -> bool:
    """Limited (TV) range 16..235? yuvj420p is full range by name; otherwise the frame's range flag decides
    (the GPU decoders give nv12 with the stream's flag: 2 = full)."""
    name = av_frame.format.name
    if name == "yuvj420p":
        return False
    if name == "nv12":
        return getattr(av_frame, "color_range", 1) != 2
    return True


def _yuv_planes(av_frame):
    """(Y, U, V) uint8 numpy views of a yuv420p / yuvj420p / nv12 frame (no copy), or None for other formats."""
    import numpy as np
    if av_frame is None:
        return None
    name = av_frame.format.name
    if name == "nv12":
        w, h = av_frame.width, av_frame.height
        p0, p1 = av_frame.planes[0], av_frame.planes[1]
        Y = np.frombuffer(p0, dtype=np.uint8, count=p0.line_size * h).reshape(h, p0.line_size)[:, :w]
        h2, w2 = (h + 1) // 2, (w + 1) // 2
        UV = np.frombuffer(p1, dtype=np.uint8, count=p1.line_size * h2).reshape(h2, p1.line_size)
        return Y, UV[:, 0:2 * w2:2], UV[:, 1:2 * w2:2]
    if name not in ("yuv420p", "yuvj420p"):
        return None
    out = []
    for i, p in enumerate(av_frame.planes[:3]):
        w = av_frame.width if i == 0 else (av_frame.width + 1) // 2
        h = av_frame.height if i == 0 else (av_frame.height + 1) // 2
        a = np.frombuffer(p, dtype=np.uint8, count=p.line_size * h).reshape(h, p.line_size)[:, :w]
        out.append(a)
    return tuple(out)


def _collapse(av_frame, fw: int, fh: int) -> tuple[int, int]:
    """Detect the reduced-resolution corner picture: flat grey (Y=U=V=128) right of / below the content.
    Returns (content w, h) in coded pixels, or (0, 0) when the frame is not collapsed."""
    import numpy as np
    planes = _yuv_planes(av_frame)
    if planes is None:
        return 0, 0
    Y, U, _ = planes
    step = max(1, fh // 344)
    ys = Y[::step * 2, ::step * 2].astype(np.int16)
    us = U[::step, ::step].astype(np.int16)
    h, w = min(ys.shape[0], us.shape[0]), min(ys.shape[1], us.shape[1])
    grey = (np.abs(ys[:h, :w] - 128) < 6) & (np.abs(us[:h, :w] - 128) < 6)
    cols = np.nonzero(grey.mean(axis=0) < 0.6)[0]
    rows = np.nonzero(grey.mean(axis=1) < 0.6)[0]
    if not len(cols) or not len(rows):
        return 0, 0
    cw = round((cols[-1] + 1) / w * fw)
    ch = round((rows[-1] + 1) / h * fh)
    if fw * 0.2 < cw < fw * 0.92 and fh * 0.2 < ch < fh * 0.92:
        return cw, ch
    return 0, 0
