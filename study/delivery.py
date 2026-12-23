"""One packet per circle: prompt.txt, study.png, study-001.png..., state.txt."""

from pathlib import Path
from uuid import uuid4

from paper import RUNS


def packet(text, image=None, root=RUNS, *, ident=None):
    out = Path(root) / (ident or uuid4().hex)
    out.mkdir(parents=True)
    (out / "prompt.txt").write_text(text.strip(), encoding="utf8")
    if image is not None:
        for i, pic in enumerate(image if isinstance(image, (list, tuple)) else [image]):
            pic.save(out / ("study.png" if not i else f"study-{i:03}.png"), compress_level=1)
    (out / "state.txt").write_text("未发送", encoding="utf8")
    return out
