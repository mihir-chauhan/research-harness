"""Which model login the studies run on, for the admin dashboard (rhweb/agent/fallback.py, docs/MODEL_FALLBACK.md).

With an executor (RH_EXECUTOR=remote) the switch lives on that machine, which sends its status to
`/internal/executor/model-status`; the site keeps the last one of each executor in `<data>/model_status.json`, so the
panel shows it after a restart too. With the models on this host, the panel reads the switch here directly.

What arrives is the executor's word and is treated as data: only plain values, bounded in depth, length and size, are
kept, and the template escapes all of it."""
from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

MAX_EXECUTORS = 5
MAX_BYTES = 64_000
STALE_S = 15 * 60                       # an executor that has said nothing for this long is shown as out of touch
_lock = threading.Lock()


def clean(value, depth: int = 0):
    """A copy of `value` with only JSON-plain values: strings cut to 300 characters, at most 60 keys or items per level,
    six levels deep. Anything else becomes None."""
    if depth > 6:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) and abs(value) < 1e15 else None     # no NaN, no absurd numbers
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, list):
        return [clean(v, depth + 1) for v in value[:60]]
    if isinstance(value, dict):
        return {str(k)[:60]: clean(v, depth + 1) for k, v in list(value.items())[:60]}
    return None


def _path(data_dir) -> Path:
    return Path(data_dir) / "model_status.json"


def load(data_dir) -> dict:
    try:
        got = json.loads(_path(data_dir).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def store(data_dir, executor: str, status: dict) -> bool:
    """Keep `status` as what `executor` reported last. False (nothing kept) when it is not an object or too large."""
    if not isinstance(status, dict):
        return False
    st = clean(status)
    if len(json.dumps(st)) > MAX_BYTES:
        return False
    name = str(executor or "executor")[:60]
    with _lock:
        all_ = load(data_dir)
        all_[name] = {"status": st, "received": time.time()}
        keep = sorted(all_.items(), key=lambda kv: float((kv[1] or {}).get("received") or 0), reverse=True)[:MAX_EXECUTORS]
        p = _path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(keep), indent=1, sort_keys=True))
        os.replace(tmp, p)
    return True


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _when(v) -> float | None:
    """A time stamp the page can show: seconds between 2000 and 2100, else None."""
    t = _num(v)
    return t if t is not None and 946684800 <= t <= 4102444800 else None


def _times(d: dict, *keys) -> dict:
    return {**d, **{k: _when(d.get(k)) for k in keys}}


def _text(v) -> str:
    """A value the page prints as text: a string, or a plain number written out; anything else is blank."""
    return v[:300] if isinstance(v, str) else str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else ""


def _event(h: dict) -> dict:
    return {"at": _when(h.get("at")), "from": _text(h.get("from")), "to": _text(h.get("to")), "reason": _text(h.get("reason"))}


SPEND_FIELDS = ("calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd", "estimated_usd")


def _shape(st: dict) -> dict:
    """The status with every field the template reads in the type it expects: a malformed report shows blanks and
    zeros, never an error page."""
    d = lambda v: v if isinstance(v, dict) else {}
    out = dict(st)
    out["keys"] = {k: bool(d(st.get("keys")).get(k)) for k in ("anthropic", "openai")}
    out["blocked"] = {k: d(v) for k, v in d(st.get("blocked")).items()}
    out["last_switch"] = _event(d(st.get("last_switch"))) if d(st.get("last_switch")) else None
    lp = d(st.get("last_probe"))
    out["last_probe"] = {"at": _when(lp.get("at")), "ok": lp.get("ok") is True, "detail": _text(lp.get("detail"))} if lp else None
    out["history"] = [_event(h) for h in st.get("history") if isinstance(h, dict)] if isinstance(st.get("history"), list) else []
    out["blocked"] = {_text(k): {"kind": _text(v.get("kind"))} for k, v in out["blocked"].items()}
    out["mode"], out["label"], out["fallback_off"] = _text(st.get("mode")), _text(st.get("label")), _text(st.get("fallback_off"))
    out["fallback_enabled"] = st.get("fallback_enabled") is not False
    for k in ("since", "next_probe", "reported_at"):
        out[k] = _when(st.get(k))
    out["spend"] = {tier: {f: _num(d(v).get(f)) or 0 for f in SPEND_FIELDS} for tier, v in d(st.get("spend")).items()}
    return out


def _entry(name: str, st: dict, received: float | None, local: bool) -> dict:
    """One machine's panel: the status as sent, plus what the template needs worked out."""
    st = _shape(st if isinstance(st, dict) else {})
    sub = st.get("subscription") if isinstance(st.get("subscription"), dict) else {}
    sub = {**sub, "status": str(sub.get("status") or "unknown") if isinstance(sub.get("status"), (str, type(None))) else "unknown",
           "measured_at": _when(sub.get("measured_at")), "blocked_until": _when(sub.get("blocked_until"))}
    windows = []
    for key, label in (("five_hour", "5-hour window"), ("seven_day", "Weekly limit")):
        w = sub.get(key) if isinstance(sub.get(key), dict) else None
        u = _num((w or {}).get("utilization"))
        if u is not None:
            windows.append({"label": label, "pct": round(max(0.0, min(1.0, u)) * 100), "resets_at": _when(w.get("resets_at"))})
    spend = st.get("spend") if isinstance(st.get("spend"), dict) else {}
    total = sum(_num((v or {}).get("cost_usd")) or 0.0 for v in spend.values() if isinstance(v, dict))
    age = time.time() - received if received else None
    return {"name": name, "local": local, "s": st, "sub": sub, "windows": windows, "spend": spend, "total_usd": total,
            "received": received, "stale": bool(age is not None and age > STALE_S), "mode": str(st.get("mode") or "unknown")}


def view(settings) -> list[dict]:
    """The panels to show: one per executor that reported (newest first), or this host's own switch."""
    if getattr(settings, "executor", "local") == "remote":
        got = {str(k): v for k, v in load(settings.data_dir).items() if isinstance(v, dict)}      # a damaged file: what can be read
        rows = sorted(got.items(), key=lambda kv: _num(kv[1].get("received")) or 0.0, reverse=True)
        return [_entry(name, v.get("status") if isinstance(v.get("status"), dict) else {}, _num(v.get("received")), False) for name, v in rows]
    if getattr(settings, "agent_backend", "") != "claude":
        return []
    from .agent import fallback
    return [_entry("this server", fallback.SWITCH.snapshot(), time.time(), True)]
