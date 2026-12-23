"""The one DeepSeek cost ledger (logs/deepseek/usage.json), shared by every process of this project.

Caps (phone_control.deepseek checks them before every request):
    a task with pictures ("vision")   ¥2        a text-only task ("text")   ¥0.5        all tasks of a day   ¥10
A day runs from noon to noon, so a night of work counts as one day. `allow(task, cny)` raises one task's cap when
the user said so ("这次放宽到 ¥X"); it applies to that task id only, and `done(task)` drops it when the task ends.

Each paid request gets its own id and goes through three steps:

    rid = ledger.reserve(task, worst_cny, purpose="agent.step", model=MODEL, kind="vision")   # before sending
    ... send ...
    ledger.settle(rid, cny=actual, ...)          # once, by id; or ledger.unknown(rid) / ledger.release(rid)

`reserve` locks the ledger across processes, re-reads it from disk and checks settled + still reserved amounts
against the task cap and the day cap; it writes the reservation (unique temporary file in the same folder, then
an atomic replace) and unlocks before the caller sends anything. No lock is held during the network request.
`settle` writes the real cost once; a second settle of the same id changes nothing. `release` (only for a request
that was certainly not sent) frees the reservation. `unknown` keeps the reserved worst case (sent, but whether it
was billed is unknown); a late usage report may still replace that estimate once. A reservation left by a process
that died stays as it is (counted against the caps) until a person looks at it.

File: {"version": 2, "day_cap_cny", "task_caps": {"vision", "text"}, "allowed": {task: cny}, "entries": [...]};
each entry has its day, task, kind, status and cost. Never the key, prompt, image or reply.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Optional

from ._server import ROOT
from ._xlock import FileLock, atomic_write

USAGE = ROOT / "logs" / "deepseek" / "usage.json"
# CNY per 1M tokens, peak list prices taken high on purpose: input cache miss / hit, output (with reasoning)
PRICE = {"miss": 2.2, "hit": 0.05, "out": 8.7}
DAY_CAP = 10.0
TASK_CAPS = {"vision": 2.0, "text": 0.5}
ROUND_CAP, TASK_CAP = DAY_CAP, TASK_CAPS["text"]     # older names


def day() -> str:
    """The spending day: noon to noon."""
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - 12 * 3600))


class BudgetError(Exception):
    """A cap would be passed (kind 'budget'), or the ledger could not be written (kind 'ledger'): nothing sent."""

    def __init__(self, kind: str, why: str = ""):
        super().__init__(f"{kind}: {why}")
        self.kind, self.why = kind, why


def cost(usage: dict) -> float:
    hit = usage.get("prompt_cache_hit_tokens", 0)
    miss = usage.get("prompt_cache_miss_tokens", max(0, usage.get("prompt_tokens", 0) - hit))
    return hit * PRICE["hit"] / 1e6 + miss * PRICE["miss"] / 1e6 + usage.get("completion_tokens", 0) * PRICE["out"] / 1e6


def read_key() -> Optional[str]:
    """In this process only; never printed, logged or passed on a command line. None in offline checks."""
    if os.environ.get("PHONE_OFFLINE") == "1":
        return None
    k = os.environ.get("DEEPSEEK_API_KEY")
    if k:
        return k.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def _counts(e: dict) -> bool:
    return e.get("status") != "released"


def _task_cap(d: dict, task_id: str, kind: str) -> float:
    allowed = d.get("allowed", {}).get(task_id)
    return float(allowed) if allowed is not None else float(d["task_caps"].get(kind, d["task_caps"]["text"]))


class Ledger:
    """One ledger file. Every read-modify-write runs under the cross-process lock with a fresh read from disk."""

    lock_timeout = 10.0

    def __init__(self, path: Path = USAGE):
        self.path = Path(path)
        self._lock = FileLock(self.path.with_name(self.path.name + ".lock"))
        self.d = self._load()

    # ---- reading ---------------------------------------------------------------------------------------------
    def _fresh(self) -> dict:
        return {"version": 2, "day_cap_cny": DAY_CAP, "task_caps": dict(TASK_CAPS), "allowed": {}, "entries": []}

    def _load(self) -> dict:
        if self.path.exists():
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if d.get("version") != 2:              # the round-based file of 12/17: read as version 2
                # (its round caps do not carry over: the caps are now per day and per kind of task)
                d = {**self._fresh(), "entries": [{**e, "day": e.get("day", "old")} for e in d.get("entries", [])],
                     "round": d.get("round")}
            d.setdefault("allowed", {})
            return d
        d = getattr(self, "d", None)
        return d if d is not None else self._fresh()      # not written yet: keep what this object holds

    def refresh(self) -> dict:
        self.d = self._load()
        return self.d

    @property
    def spent(self) -> float:
        """Today's settled + reserved + unknown (the worst case of requests not yet settled counts in full)."""
        self.refresh()
        today = day()
        return round(sum(e.get("cny", 0) for e in self.d["entries"] if _counts(e) and e.get("day") == today), 6)

    def cap_for(self, task_id: str, kind: str = "text") -> float:
        self.refresh()
        return _task_cap(self.d, task_id, kind)

    def task_spent(self, task_id: str) -> float:
        self.refresh()
        return round(sum(e.get("cny", 0) for e in self.d["entries"] if _counts(e) and e.get("task") == task_id), 6)

    def requests(self, task_id: Optional[str] = None) -> int:
        self.refresh()
        return sum(1 for e in self.d["entries"] if _counts(e) and (task_id is None or e.get("task") == task_id))

    def pending(self) -> list[dict]:
        self.refresh()
        return [e for e in self.d["entries"] if e.get("status") in ("reserved", "unknown")]

    # ---- writing (locked) ------------------------------------------------------------------------------------
    def _write(self, d: dict):
        atomic_write(self.path, json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8"))
        self.d = d

    def _locked(self, fn):
        try:
            self._lock.acquire(timeout=self.lock_timeout)
        except TimeoutError:
            raise BudgetError("ledger", "the cost ledger is locked by another process") from None
        try:
            d = self._load()
            return fn(d)
        finally:
            self._lock.release()

    def reserve(self, task_id: str, worst: float, purpose: str = "", model: str = "", kind: str = "text") -> str:
        """Reserve WORST CNY for one request; returns its id. Raises BudgetError (nothing written) if a cap would
        be passed or the ledger cannot be written. Call before sending; send only after it returned."""
        rid = uuid.uuid4().hex[:12]
        today = day()

        def go(d):
            used = sum(e.get("cny", 0) for e in d["entries"] if _counts(e) and e.get("day") == today)
            task_used = sum(e.get("cny", 0) for e in d["entries"] if _counts(e) and e.get("task") == task_id)
            if used + worst > d["day_cap_cny"] + 1e-12:
                raise BudgetError("budget", f"today's cap ¥{d['day_cap_cny']} would be passed (spent ¥{used:.4f})")
            cap = _task_cap(d, task_id, kind)
            if task_used + worst > cap + 1e-12:
                raise BudgetError("budget", f"the task's cap ¥{cap} would be passed (spent ¥{task_used:.4f})")
            d["entries"].append({"t": time.strftime("%H:%M:%S"), "day": today, "id": rid, "status": "reserved",
                                 "purpose": purpose, "task": task_id, "kind": kind, "model": model, "ok": None,
                                 "error": None, "in_tok": 0, "hit": 0, "out": 0, "ms": None, "cny": round(worst, 6)})
            try:
                self._write(d)
            except OSError as e:
                raise BudgetError("ledger", f"could not write the reservation ({type(e).__name__})") from None
            return rid
        return self._locked(go)

    def allow(self, task_id: str, cny: float):
        """The user allowed this one task up to CNY (until `done`)."""
        def go(d):
            d.setdefault("allowed", {})[task_id] = round(float(cny), 4)
            self._write(d)
        return self._locked(go)

    def done(self, task_id: str):
        """The task ended: its raised cap (if any) no longer applies."""
        def go(d):
            if d.get("allowed", {}).pop(task_id, None) is not None:
                self._write(d)
        return self._locked(go)

    def summary(self, days: int = 7) -> dict:
        """Spending by day and by task (newest first), today's room, and requests not yet settled."""
        self.refresh()
        by_day: dict[str, float] = {}
        by_task: dict[str, dict] = {}
        for e in self.d["entries"]:
            if not _counts(e):
                continue
            by_day[e.get("day", "old")] = by_day.get(e.get("day", "old"), 0) + e.get("cny", 0)
            t = by_task.setdefault(e.get("task") or "?", {"cny": 0.0, "requests": 0, "day": e.get("day", "old"),
                                                          "kind": e.get("kind", "text")})
            t["cny"] += e.get("cny", 0)
            t["requests"] += 1
        today = day()
        return {"today": today, "spent_today_cny": round(by_day.get(today, 0), 4),
                "day_cap_cny": self.d["day_cap_cny"], "task_caps_cny": self.d["task_caps"],
                "allowed": self.d.get("allowed", {}),
                "days": {k: round(v, 4) for k, v in sorted(by_day.items(), reverse=True)[:days]},
                "tasks": {k: {**v, "cny": round(v["cny"], 4)} for k, v in
                          sorted(by_task.items(), key=lambda kv: kv[1]["day"], reverse=True)[:20]},
                "not_settled": len(self.pending())}

    def _update(self, rid: str, allowed: tuple, **fields) -> bool:
        def go(d):
            for e in d["entries"]:
                if e.get("id") == rid:
                    if e.get("status") not in allowed:
                        return False                       # settled once already: never twice
                    e.update(fields)
                    self._write(d)
                    return True
            return False
        return self._locked(go)

    def settle(self, rid: str, cny: float, ok: Optional[bool] = True, error: Optional[str] = None, in_tok: int = 0,
               hit: int = 0, out: int = 0, ms: Optional[int] = None) -> bool:
        """The real cost of request RID (once). A request marked unknown may still be settled by its late usage."""
        return self._update(rid, ("reserved", "unknown"), status="settled", cny=round(cny, 6), ok=ok, error=error,
                            in_tok=in_tok, hit=hit, out=out, ms=ms)

    def unknown(self, rid: str, error: str, ms: Optional[int] = None) -> bool:
        """Sent, but whether it was billed is not known: keep the reserved worst case."""
        return self._update(rid, ("reserved",), status="unknown", ok=False, error=error, ms=ms)

    def release(self, rid: str, why: str = "cancelled before sending") -> bool:
        """Only for a request that was certainly never sent: frees its reservation."""
        return self._update(rid, ("reserved",), status="released", cny=0.0, ok=False, error=why)

    def add(self, **e):
        """A finished request recorded in one step (older callers)."""
        def go(d):
            d["entries"].append({"t": time.strftime("%H:%M:%S"), "day": day(), "id": uuid.uuid4().hex[:12],
                                 "status": "settled", **e})
            self._write(d)
        return self._locked(go)

    def new_round(self) -> Optional[Path]:
        """Keep the old ledger beside the new one (usage-<date>.json) and start an empty one."""
        def go(d):
            if not self.path.exists():
                return None
            old = self.path.with_name(f"usage-{d.get('round') or time.strftime('%Y%m%d-%H%M')}.json")
            os.replace(self.path, old)
            self.d = self._fresh()
            return old
        return self._locked(go)
