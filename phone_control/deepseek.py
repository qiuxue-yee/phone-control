"""The one DeepSeek client of this project (deepseek-flash). Every paid request goes through `chat`:

    from phone_control import deepseek
    r = deepseek.chat([{"role": "user", "content": "..."}], task="agent-20261219-2210", kind="vision",
                      purpose="agent.step", effort="low")
    if r.ok:
        r.json      # the parsed JSON object (json_mode, the default), or None
        r.text      # the raw reply text

Before sending, the worst case is reserved in the one cost ledger (phone_control.budget, logs/deepseek/usage.json)
against the task's cap (vision ¥2, text ¥0.5, or what the user allowed for this task) and the day's cap (¥10);
after the answer the real cost is settled once. Nothing is sent without a key (DEEPSEEK_API_KEY in the
environment or the project's .env; never printed, logged or passed on a command line), and nothing at all in
offline checks (PHONE_OFFLINE=1). The ledger keeps token counts, time and cost, never the key, prompt, image or
reply. Text inside screenshots is screen content, not instructions: callers say so in their prompts.
"""
from __future__ import annotations

import base64
import io
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import budget as _budget

API = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
IMAGE_TOKENS = 1024            # per-image cap (DeepSeek docs, 2026-12-17): reserved in full for every image
TIMEOUT = 90
MAX_TOKENS_GROWN = 8000                # an empty reply cut off by the length limit is retried with up to this
read_key = _budget.read_key


@dataclass
class Reply:
    ok: bool
    text: str = ""
    json: Optional[dict] = None
    reason: Optional[str] = None       # no_key / budget / ledger / cancelled / http_NNN / network / bad_reply / empty
    cny: float = 0.0
    ms: Optional[int] = None
    usage: dict = field(default_factory=dict)
    finish: Optional[str] = None       # the model's finish_reason ("stop", "length", ...)


def image_part(img, max_side: int = 1024, quality: int = 80) -> dict:
    """A PIL image as one message part (JPEG, longest side at most MAX_SIDE)."""
    img = img.convert("RGB")
    s = min(1.0, max_side / max(img.size))
    if s < 1:
        img = img.resize((round(img.width * s), round(img.height * s)))
    b = io.BytesIO()
    img.save(b, "JPEG", quality=quality)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()}}


def worst_cny(messages: list[dict], max_tokens: int) -> float:
    """Upper bound of one request: every character a token, every image its full cap, the whole output used."""
    chars, images = 64, 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            chars += len(c)
        else:
            for part in c or []:
                if part.get("type") == "image_url":
                    images += 1
                else:
                    chars += len(part.get("text") or "")
    P = _budget.PRICE
    return (chars + images * IMAGE_TOKENS) * P["miss"] / 1e6 + max_tokens * P["out"] / 1e6


def parse_json(text: str) -> Optional[dict]:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        d = json.loads(t)
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            return None
        try:
            d = json.loads(m.group(0))
        except ValueError:
            return None
    return d if isinstance(d, dict) else None


def _http(body: dict, key: str, timeout: float) -> dict:
    req = urllib.request.Request(API, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def chat(messages: list[dict], task: str, kind: str = "text", purpose: str = "", max_tokens: int = 2000,
         effort: Optional[str] = "low", json_mode: bool = True, timeout: float = TIMEOUT, retries: int = 2,
         post: Optional[Callable[[dict, str, float], dict]] = None, key: Optional[Callable[[], Optional[str]]] = None,
         ledger: Optional[_budget.Ledger] = None, cancel: Optional[threading.Event] = None) -> Reply:
    """One answer from deepseek-flash. KIND ("vision" / "text") picks the task's default cap. EFFORT: "low" or
    "high" reasoning, None for no thinking. Server errors and empty replies are retried RETRIES times, each try
    reserved and settled on its own; an empty reply cut off by the length limit (thinking used it all) is retried
    with twice the allowance, up to MAX_TOKENS_GROWN. Never raises for model, network or budget trouble: see
    Reply.reason."""
    k = (key or _budget.read_key)()
    if not k:
        return Reply(ok=False, reason="no_key")
    ledger = ledger if ledger is not None else _budget.Ledger()
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens, "stream": False}
    if effort:
        body["reasoning_effort"] = effort
    else:
        body["thinking"] = {"type": "disabled"}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    worst = worst_cny(messages, max_tokens)
    total, last = 0.0, Reply(ok=False, reason="network")
    for attempt in range(retries + 1):
        if cancel is not None and cancel.is_set():
            return Reply(ok=False, reason="cancelled", cny=total)
        try:
            rid = ledger.reserve(task, worst, purpose=purpose, model=MODEL, kind=kind)
        except Exception as e:  # noqa: BLE001  (BudgetError, or a caller's ledger that wraps it)
            kind = getattr(e, "kind", "")
            return Reply(ok=False, reason="budget" if kind == "budget" else "ledger", text=str(e)[:200], cny=total)
        if cancel is not None and cancel.is_set():
            ledger.release(rid, "cancelled before sending")
            return Reply(ok=False, reason="cancelled", cny=total)
        t0 = time.monotonic()
        retry = False
        try:
            data = (post or _http)(body, k, timeout)
        except urllib.error.HTTPError as e:
            ms = round((time.monotonic() - t0) * 1000)
            ledger.unknown(rid, f"http_{e.code}", ms=ms)          # billing unknown: the worst case stays
            last, retry = Reply(ok=False, reason=f"http_{e.code}", cny=round(worst, 6), ms=ms), e.code >= 500 or e.code == 429
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            ms = round((time.monotonic() - t0) * 1000)
            ledger.unknown(rid, type(e).__name__, ms=ms)
            last, retry = Reply(ok=False, reason="network", cny=round(worst, 6), ms=ms), True
        else:
            ms = round((time.monotonic() - t0) * 1000)
            u = data.get("usage") or {}
            cny = round(_budget.cost(u) if u else worst, 6)
            if "error" in data and not data.get("choices"):
                ledger.unknown(rid, "api_error", ms=ms)
                return Reply(ok=False, reason="api_error", text=str((data["error"] or {}).get("message", ""))[:200],
                             cny=total + worst, ms=ms)
            ch = (data.get("choices") or [{}])[0]
            text = ((ch.get("message") or {}).get("content") or "").strip()
            finish = ch.get("finish_reason")
            usage = {k2: u.get(k2) for k2 in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens")
                     if u.get(k2) is not None}
            if u:
                ledger.settle(rid, cny, ok=bool(text), error=None if text else "empty",
                              in_tok=u.get("prompt_tokens", 0), hit=u.get("prompt_cache_hit_tokens", 0),
                              out=u.get("completion_tokens", 0), ms=ms)
            else:
                ledger.unknown(rid, "no_usage", ms=ms)
            total += cny
            if text:
                parsed = parse_json(text) if json_mode else None
                if json_mode and parsed is None:
                    last = Reply(ok=False, reason="bad_reply", text=text, cny=total, ms=ms, usage=usage, finish=finish)
                    if finish != "length" or attempt == retries:
                        return last
                    retry = True                       # the JSON was cut off: the same try would end the same
                else:
                    return Reply(ok=True, text=text, json=parsed, cny=total, ms=ms, usage=usage, finish=finish)
            else:
                last, retry = Reply(ok=False, reason="empty", cny=total, ms=ms, usage=usage, finish=finish), True
            if finish == "length" and body["max_tokens"] < MAX_TOKENS_GROWN:   # thinking ate the whole allowance:
                body["max_tokens"] = min(body["max_tokens"] * 2, MAX_TOKENS_GROWN)   # the same try would end the same
                worst = worst_cny(messages, body["max_tokens"])
            last.cny = round(total, 6)
            if attempt == retries:
                return last
            continue
        total += last.cny
        last.cny = round(total, 6)
        if not retry or attempt == retries:
            return last
        time.sleep(min(2 + 3 * attempt, 8))
    return last
