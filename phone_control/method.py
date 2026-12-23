"""Saved methods: what a checked agent card did, run again locally without the model.

    phone method save JOB NAME [--param TEXT ...]   keep the steps of a finished agent job (JOB: its folder name
                                                     under logs/jobs, or "latest"); each TEXT (a name it typed or
                                                     tapped, e.g. 测速A) becomes a parameter a card can replace
    phone method list | show NAME | rm NAME

A card uses one with "method": {"name": NAME, "args": {"测速A": "新名字"}} (or `phone agent start CARD --method NAME`).
The program then does the steps itself, before asking the model anything: before each position tap it finds on the
current screen what that tap hit when it was recorded - the text at or near it (after the args are put in), checked
against a small picture of the spot, or the picture alone when it is the only place it matches - and taps there.
Anything it cannot find, a step that fails, or a PC check that does not pass hands the job to DeepSeek from the
screen as it is. Dangerous taps go through the same checks as the model's.

Recording (every agent job, in memory): the screen before each batch (a small grey signature, the text with
positions) and every action that went through, with its anchor. When a job ends done and its PC check passed, the
job folder gets trace.json and anchors/*.png. Detours are cut: when the screen comes back to one seen two or more
batches before and nothing in between typed, cleared, pressed keys, selected or passed a danger check, what was done
in between is dropped (opened a folder to look, came back). Methods live in logs/methods/<name>/.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
METHOD_DIR = ROOT / "logs" / "methods"
JOBS_DIR = ROOT / "logs" / "jobs"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
POSITIONAL = {"tap", "long-press"}
SKIP = {"zoom"}                                   # looking only: not part of a method
LASTING = {"type", "clear", "key", "select"}      # a batch with one of these is never cut as a detour
NEAR = 0.12                                       # text this close to a tap (screen fractions) anchors it
PATCH = 0.05                                      # the picture of the spot: this share of the screen width, square
MATCH, CONFIRM = 0.90, 0.55                       # picture alone: needs MATCH; picture under found text: CONFIRM


def _sq(t: Any) -> str:
    return re.sub(r"\s+", "", str(t or ""))


def fill(text: str, args: Optional[dict]) -> str:
    """TEXT with every recorded value in ARGS replaced (longest first, so 测速A2 is not hit by 测速A)."""
    for old in sorted(args or {}, key=len, reverse=True):
        text = text.replace(old, str(args[old]))
    return text


# ---- recording ---------------------------------------------------------------------------------------------------
def anchor_for(x: float, y: float, img, items: list[dict]) -> dict:
    """What a tap at X, Y hit: the nearest text within NEAR (with the offset from it) and a small picture."""
    a: dict = {"x": round(x, 4), "y": round(y, 4)}
    best = None
    for it in items or []:
        t = str(it.get("text") or "").strip()
        if not t:
            continue
        w, h = float(it.get("w") or 0), float(it.get("h") or 0)
        inside = abs(x - it["x"]) <= w / 2 + 0.01 and abs(y - it["y"]) <= h / 2 + 0.01
        d = 0.0 if inside else ((x - it["x"]) ** 2 + (y - it["y"]) ** 2) ** 0.5
        if d <= NEAR and (best is None or d < best[0]):
            best = (d, it, t)
    if best:
        _, it, t = best
        a["text"] = t
        a["dx"], a["dy"] = round(x - it["x"], 4), round(y - it["y"], 4)
    if img is not None:
        a["patch"] = _crop(img, x, y)
    return a


def _crop(img, x: float, y: float):
    W, H = img.size
    r = max(8, int(W * PATCH / 2))
    cx, cy = int(x * W), int(y * H)
    return img.crop((max(0, cx - r), max(0, cy - r), min(W, cx + r), min(H, cy + r))).convert("L")


class Recorder:
    """The agent's trace: observations (signature + the actions after it) and anchors. Written only for a job that
    ended done with a passed PC check."""

    def __init__(self):
        self.obs: list[dict] = []

    def observe(self, sig) -> None:
        self.obs.append({"sig": sig, "acts": []})

    def action(self, argv: list[str], anchor: Optional[dict] = None, danger: bool = False) -> None:
        if not self.obs:
            self.observe(None)
        if argv and argv[0] in SKIP:
            return
        self.obs[-1]["acts"].append({"argv": list(argv), "anchor": anchor, "danger": danger})

    def steps(self) -> list[dict]:
        """The actions, with detours cut (see the module notes)."""
        from .agent import same_screen
        kept: list[dict] = []
        for o in self.obs:
            idx = None
            if o["sig"] is not None:
                for j in range(len(kept) - 1):                 # an earlier screen, not the one just before
                    if kept[j]["sig"] is not None and same_screen(kept[j]["sig"], o["sig"]):
                        idx = j
                        break
            if idx is not None:
                between = [a for k in kept[idx:] for a in k["acts"]]
                if not any(a["argv"][0] in LASTING or a["danger"] for a in between):
                    kept = kept[:idx + 1]
                    kept[idx] = {"sig": kept[idx]["sig"], "acts": []}
                    kept[idx]["acts"] = list(o["acts"])
                    continue
            kept.append({"sig": o["sig"], "acts": list(o["acts"])})
        return [a for k in kept for a in k["acts"]]

    def write(self, folder: Path, card: dict) -> Optional[Path]:
        steps = self.steps()
        if not steps:
            return None
        anchors = folder / "anchors"
        anchors.mkdir(parents=True, exist_ok=True)
        out = []
        for i, st in enumerate(steps, 1):
            a = dict(st["anchor"] or {}) if st["anchor"] else None
            if a and a.get("patch") is not None:
                a["patch"].save(anchors / f"step-{i:02d}.png")
                a["patch"] = f"step-{i:02d}.png"
            out.append({"argv": st["argv"], "anchor": a, "danger": st["danger"]})
        trace = {"app": card.get("app"), "goal": card.get("goal"), "success": card.get("success"),
                 "verify": card.get("verify"), "allow": card.get("allow"), "steps": out,
                 "raw": sum(len(o["acts"]) for o in self.obs), "made": time.strftime("%Y-%m-%d %H:%M:%S")}
        p = folder / "trace.json"
        p.write_text(json.dumps(trace, ensure_ascii=False, indent=1), encoding="utf-8")
        return p


# ---- finding a recorded spot again -------------------------------------------------------------------------------
def _match(img, patch, near: Optional[tuple[float, float]] = None) -> tuple[float, Optional[tuple[float, float]], float]:
    """(best score, its centre as fractions, best score elsewhere) of PATCH in IMG. Elsewhere = farther than one
    patch from the best spot. NEAR: score at that spot only."""
    import cv2
    import numpy as np
    g = np.asarray(img.convert("L"), dtype=np.uint8)
    p = np.asarray(patch.convert("L"), dtype=np.uint8)
    H, W = g.shape
    ph, pw = p.shape
    if ph >= H or pw >= W or p.std() < 1:
        return 0.0, None, 0.0
    if near is not None:
        cx, cy = int(near[0] * W), int(near[1] * H)
        x0, y0 = max(0, cx - pw), max(0, cy - ph)
        win = g[y0:min(H, cy + ph), x0:min(W, cx + pw)]
        if win.shape[0] < ph or win.shape[1] < pw:
            return 0.0, None, 0.0
        res = cv2.matchTemplate(win, p, cv2.TM_CCOEFF_NORMED)
        _, best, _, loc = cv2.minMaxLoc(res)
        return float(best), ((x0 + loc[0] + pw / 2) / W, (y0 + loc[1] + ph / 2) / H), 0.0
    res = cv2.matchTemplate(g, p, cv2.TM_CCOEFF_NORMED)
    _, best, _, loc = cv2.minMaxLoc(res)
    masked = res.copy()
    masked[max(0, loc[1] - ph):loc[1] + ph, max(0, loc[0] - pw):loc[0] + pw] = -1
    other = float(masked.max()) if masked.size else 0.0
    return float(best), ((loc[0] + pw / 2) / W, (loc[1] + ph / 2) / H), other


def find(anchor: dict, img, items: list[dict], args: Optional[dict], folder: Path) -> tuple[Optional[list[float]], str]:
    """Where to tap now for a recorded ANCHOR, or (None, why)."""
    from PIL import Image
    patch = None
    if anchor.get("patch"):
        try:
            with Image.open(folder / anchor["patch"]) as im:
                patch = im.convert("L")
        except OSError:
            patch = None
    if anchor.get("text"):
        want = _sq(fill(anchor["text"], args))
        hits = [it for it in items or [] if _sq(it.get("text")) == want]
        if hits:
            it = min(hits, key=lambda h: (h["x"] - anchor["x"] + anchor["dx"]) ** 2 + (h["y"] - anchor["y"] + anchor["dy"]) ** 2)
            pt = [round(it["x"] + anchor["dx"], 4), round(it["y"] + anchor["dy"], 4)]
            if not (0 < pt[0] < 1 and 0.04 < pt[1] < 1):
                return None, f"「{want}」 is there, but the spot next to it is off the screen"
            # the text is the anchor; the picture only guards against a different thing at that spot. A spot whose
            # text itself changed with the args (a renamed folder's label) is not compared.
            if patch is not None and fill(anchor["text"], args) == anchor["text"]:
                score, _, _ = _match(img, patch, near=tuple(pt))
                if score < CONFIRM:
                    return None, f"「{want}」 found, but the spot does not look like it did (match {score:.2f})"
            return pt, f"text 「{want}」"
        if patch is None:
            return None, f"「{want}」 is not on the screen"
    if patch is None:
        return None, "nothing recorded to find this spot by"
    score, pt, other = _match(img, patch)
    if pt is None or score < MATCH:
        return None, f"the picture of the spot is not on the screen (best match {score:.2f})"
    d = ((pt[0] - anchor["x"]) ** 2 + (pt[1] - anchor["y"]) ** 2) ** 0.5
    if other >= MATCH - 0.03 and d > 0.03:
        # a plain spot (12-20: "tap empty space to close the card") looks alike in many places: it is fine where it
        # was if it still looks the same right there
        here, at, _ = _match(img, patch, near=(anchor["x"], anchor["y"]))
        if at is not None and here >= MATCH:
            return [round(anchor["x"], 4), round(anchor["y"], 4)], f"plain spot, same place (match {here:.2f})"
        return None, f"the picture of the spot matches in more than one place (match {score:.2f} / {other:.2f})"
    return [round(pt[0], 4), round(pt[1], 4)], f"picture (match {score:.2f})"


def command(step: dict, args: Optional[dict]) -> list[str]:
    """The step's action with ARGS put into its texts (positions stay; the replay replaces them)."""
    return [fill(a, args) for a in step["argv"]]


# ---- the store ---------------------------------------------------------------------------------------------------
class MethodError(ValueError):
    pass


def _dir(name: str, d: Optional[Path] = None) -> Path:
    if not NAME_RE.match(name or ""):
        raise MethodError("做法名字只用小写字母、数字和短横线，例如 gn-new-folder")
    return (d or METHOD_DIR) / name


def load(name: str, d: Optional[Path] = None) -> dict:
    p = _dir(name, d) / "method.json"
    if not p.is_file():
        raise MethodError(f"没有叫 {name} 的做法（phone method list）")
    m = json.loads(p.read_text(encoding="utf-8"))
    m["folder"] = str(p.parent)
    return m


def save(job: Path, name: str, params: list[str], d: Optional[Path] = None) -> dict:
    """Keep JOB's trace as method NAME. PARAMS: texts of the trace a card may replace."""
    src = job / "trace.json"
    if not src.is_file():
        raise MethodError(f"{job.name} 没有可存的记录（只有做成并且电脑核对通过的卡才有 trace.json）")
    trace = json.loads(src.read_text(encoding="utf-8"))
    text = json.dumps(trace["steps"], ensure_ascii=False)
    missing = [p for p in params if p not in text]
    if missing:
        raise MethodError(f"参数 {missing} 在这次的步骤里没出现（打的字、点的字里都没有）")
    dst = _dir(name, d)
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    if (job / "anchors").is_dir():
        shutil.copytree(job / "anchors", dst / "anchors")
    m = {"name": name, "params": params, "from_job": job.name, **trace}
    for st in m["steps"]:
        if st.get("anchor") and st["anchor"].get("patch"):
            st["anchor"]["patch"] = "anchors/" + st["anchor"]["patch"]
    (dst / "method.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"name": name, "steps": len(m["steps"]), "raw_actions": trace.get("raw"), "params": params}


def listing(d: Optional[Path] = None) -> list[dict]:
    d = d or METHOD_DIR
    out = []
    for p in sorted(d.glob("*/method.json")) if d.is_dir() else []:
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        out.append({"name": m["name"], "app": m.get("app"), "steps": len(m["steps"]), "params": m.get("params"),
                    "goal": (m.get("goal") or "")[:80], "made": m.get("made")})
    return out


def latest_job(d: Optional[Path] = None) -> Optional[Path]:
    d = d or JOBS_DIR
    for f in sorted(d.glob("agent-*"), reverse=True):
        if (f / "trace.json").is_file():
            return f
    return None


def cli(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = list(argv)
    cmd = args.pop(0) if args else "help"
    try:
        if cmd == "list":
            print(json.dumps(listing(), ensure_ascii=False, indent=1))
            return 0
        if cmd == "show" and args:
            m = load(args[0])
            m["steps"] = [" ".join(shlex.quote(a) for a in s["argv"])
                          + (f"   ← {s['anchor'].get('text') or 'picture'}" if s.get("anchor") else "")
                          for s in m["steps"]]
            print(json.dumps(m, ensure_ascii=False, indent=1))
            return 0
        if cmd == "rm" and args:
            p = _dir(args[0])
            if not p.is_dir():
                raise MethodError(f"没有叫 {args[0]} 的做法")
            shutil.rmtree(p)
            print(f"删掉了做法 {args[0]}")
            return 0
        if cmd == "save" and len(args) >= 2:
            params = []
            while "--param" in args:
                i = args.index("--param")
                params.append(args[i + 1])
                del args[i:i + 2]
            job = latest_job() if args[0] == "latest" else JOBS_DIR / args[0]
            if job is None or not job.is_dir():
                raise MethodError("找不到这个任务（logs/jobs 下的文件夹名，或 latest）")
            print(json.dumps(save(job, args[1], params), ensure_ascii=False, indent=1))
            return 0
    except MethodError as e:
        print(f"做法：{e}")
        return 2
    print(__doc__)
    return 0 if cmd in ("help", "-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
