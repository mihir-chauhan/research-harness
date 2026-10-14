"""Which login the model work uses, and the automatic switch between them (docs/MODEL_FALLBACK.md).

In order of preference:

  1. `subscription`   the Claude CLI's own login (the plan's usage credits): the default, what this host always used
  2. `anthropic_api`  a paid Anthropic API key, ANTHROPIC_FALLBACK_API_KEY, given to the Claude CLI instead of the login
  3. `openai`         a paid OpenAI key, OPENAI_FALLBACK_API_KEY (or OPENAI_API_KEY), for the calls that need no tools
                      (the questions for an idea, the brief, the study assistant). Studies, revisions and Claude review
                      seats cannot run on it: they wait until a Claude login is back.

A call that the subscription refuses because its usage limit is reached (the CLI's own words, or a rate-limit event
whose status is `rejected`) moves this host to the next tier that is configured, and the call is made again there at
once: a study that was cut off continues from its last finished stage on the key. While on a key, the subscription is
asked again every RH_MODEL_PROBE_S seconds (default 300; not before the reset time the CLI reported, when it reported
one) with one tiny call, and the host moves back as soon as it answers. What the keys cost (tokens, and dollars as
Claude Code reports them or as estimated from the price table) is counted and kept in `<data>/model_fallback.json`, so
it survives restarts; `snapshot()` is what the admin dashboard shows. No key is ever written there or logged.

The switch is off, and every failure is the plain error it always was, when no fallback key is set, and with
RH_MODEL_AUTH=api (a key is the primary: the host uses its keys as before)."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from pathlib import Path

log = logging.getLogger("rhweb.agent.fallback")

SUBSCRIPTION, ANTHROPIC, OPENAI, WAITING = "subscription", "anthropic_api", "openai", "waiting"
TIERS = (SUBSCRIPTION, ANTHROPIC, OPENAI)
CLAUDE_TIERS = (SUBSCRIPTION, ANTHROPIC)
LABELS = {SUBSCRIPTION: "Claude subscription (usage credits)", ANTHROPIC: "Anthropic API key (fallback)",
          OPENAI: "OpenAI API key (fallback)", WAITING: "No model available: work waits"}
HISTORY = 30
KEY_RETRY_S = 3600                      # a key that was refused (no credit, a wrong key) is tried again after this

# What the Claude CLI says when the plan's limit is reached ("You've hit your limit · resets 3pm", "Claude AI usage limit
# reached|1760000000"), and when its login is gone. Only ever matched against an error, never against a model's answer.
LIMIT_RE = re.compile(r"you(?:'|’)ve hit your (?:\S+ ){0,3}limit|usage limit reached|out of (?:extra )?usage"
                      r"|(?:weekly|5-hour|five-hour|session|opus) limit (?:reached|hit)|limit reached\|\d{9,}", re.I)
LOGIN_RE = re.compile(r"oauth token (?:has )?expired|please run /login|not logged in|invalid bearer token|"
                      r"oauth (?:authentication|token) (?:is )?(?:invalid|revoked)", re.I)
CREDIT_RE = re.compile(r"credit balance (?:is )?too low|insufficient_quota|exceeded your current quota|billing_error", re.I)
KEY_RE = re.compile(r"invalid (?:x-)?api[ -]key|incorrect api key|invalid_api_key|authentication_error|permission_error", re.I)
RESET_EPOCH = re.compile(r"\|(\d{10})\b")

# $ per million tokens: (input, output). Cache writes are 1.25x (5 min) or 2x (1 hour) input, cache reads 0.1x. Only
# for an estimate when Claude Code did not report its own figure (a run that was stopped before its last line).
PRICES = {"opus": (4.0, 20.0), "sonnet": (2.0, 10.0), "haiku": (1.0, 5.0), "fable": (10.0, 50.0)}


class LimitHit(Exception):
    """The tier refused the call for a reason the next tier fixes: a usage limit, a lost login, no credit, a bad key."""

    def __init__(self, kind: str, detail: str = "", resets_at: float | None = None):
        super().__init__(kind)
        self.kind, self.detail, self.resets_at = kind, detail[:300], resets_at


def _unavailable(msg: str):
    from .backends import ModelUnavailable  # an AgentError, so every caller that handles a failed model call handles this one
    return ModelUnavailable(msg)


def classify(text: str, tier: str) -> str | None:
    """Why a failed call failed, when it is a reason to move on: `limit`, `login`, `credit` or `key`. None otherwise
    (a timeout, a crash, an ordinary error: those are not the login's fault and are not retried elsewhere)."""
    t = str(text or "")
    if tier == SUBSCRIPTION:
        if LIMIT_RE.search(t):
            return "limit"
        if LOGIN_RE.search(t):
            return "login"
        return None
    if CREDIT_RE.search(t):
        return "credit"
    if KEY_RE.search(t):
        return "key"
    return None


def refused(info: dict | None) -> bool:
    """A rate-limit event that means the call was refused: `rejected`, unless the plan's extra usage carried it."""
    info = info if isinstance(info, dict) else {}
    return info.get("status") == "rejected" and not info.get("isUsingOverage")


def reset_epoch(text: str) -> float | None:
    m = RESET_EPOCH.search(str(text or ""))
    return float(m.group(1)) if m else None


def anthropic_key() -> str:
    return (os.environ.get("ANTHROPIC_FALLBACK_API_KEY") or "").strip()


def openai_key() -> str:
    return (os.environ.get("OPENAI_FALLBACK_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()


def openai_model() -> str:
    return (os.environ.get("RH_OPENAI_FALLBACK_MODEL") or "gpt-5").strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def estimate_usd(model: str, usage: dict) -> float:
    """Dollars for one call's token counts at list price (an estimate)."""
    m = str(model or "").lower()
    if m.startswith(("gpt", "chatgpt", "o1", "o3", "o4")):
        pin, pout = _env_float("RH_OPENAI_PRICE_IN", 1.25), _env_float("RH_OPENAI_PRICE_OUT", 10.0)
    else:
        pin, pout = next((p for k, p in PRICES.items() if k in m), PRICES["opus"])
    n = lambda k: float(usage.get(k) or 0)
    return (n("input_tokens") * pin + n("output_tokens") * pout + n("cache_read_input_tokens") * pin * 0.1
            + n("cache_creation_input_tokens") * pin * 1.25) / 1e6


def _blank_spend() -> dict:
    return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
            "cost_usd": 0.0, "estimated_usd": 0.0, "first": None, "last": None, "by_model": {}}


def _blank() -> dict:
    return {"mode": SUBSCRIPTION, "since": time.time(), "last_switch": None, "history": [],
            "subscription": {"status": "unknown", "blocked_until": None, "five_hour": None, "seven_day": None,
                             "overage": None, "measured_at": None, "last_ok": None, "last_limit": None},
            "blocked": {},             # tier -> {"kind", "at", "until"} for a key that was refused
            "spend": {ANTHROPIC: _blank_spend(), OPENAI: _blank_spend()},
            "next_probe": None, "last_probe": None}


class Switch:
    """The host's one switch. Thread-safe; every change is written to disk at once."""

    def __init__(self):
        self.lock = threading.RLock()
        self.path: Path | None = None
        self.state = _blank()
        self.prober = None                  # () -> (ok: bool, detail: str, info: dict | None); set by the Claude backend
        self.probing = False
        self.version = 0                    # changes with every write: the executor reports a new version to the site

    # ---- set-up and storage
    def configure(self, data_dir, prober=None) -> None:
        with self.lock:
            path = Path(data_dir) / "model_fallback.json"
            if path != self.path:
                self.path = path
                self.state = self._load(path)
            if prober is not None:
                self.prober = prober

    @staticmethod
    def _load(path: Path) -> dict:
        st = _blank()
        try:
            got = json.loads(path.read_text())
        except (OSError, ValueError):
            return st
        if not isinstance(got, dict):
            return st
        for k, v in got.items():
            if k in st and isinstance(v, type(st[k])) and isinstance(st[k], dict):
                st[k] = {**st[k], **v}
            elif k in st and (st[k] is None or isinstance(v, type(st[k]))):
                st[k] = v
        for tier in (ANTHROPIC, OPENAI):          # a damaged file: wrong inner types count from zero, never break a call
            got_sp = st["spend"].get(tier) if isinstance(st["spend"].get(tier), dict) else {}
            sp = _blank_spend()
            for k, v in sp.items():
                g = got_sp.get(k)
                try:
                    if isinstance(v, (int, float)) and isinstance(g, (int, float)) and not isinstance(g, bool) and math.isfinite(g):
                        sp[k] = type(v)(g)
                    elif k in ("first", "last") and isinstance(g, (int, float)) and math.isfinite(g):
                        sp[k] = g
                except (OverflowError, ValueError):     # a number too big for a float: counted from zero
                    pass
            bm = got_sp.get("by_model")
            def fin(x) -> bool:
                try:
                    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                except OverflowError:
                    return False
            sp["by_model"] = {str(m): {"calls": int(r.get("calls")) if fin(r.get("calls")) else 0,
                                       "cost_usd": float(r.get("cost_usd")) if fin(r.get("cost_usd")) else 0.0}
                              for m, r in (bm.items() if isinstance(bm, dict) else []) if isinstance(r, dict)}
            st["spend"][tier] = sp
        if not isinstance(st["subscription"].get("blocked_until"), (int, float, type(None))):
            st["subscription"]["blocked_until"] = None
        st["blocked"] = {k: v for k, v in st["blocked"].items() if isinstance(v, dict) and isinstance(v.get("until"), (int, float))}
        st["history"] = [h for h in st["history"] if isinstance(h, dict)][-HISTORY:]
        if st["mode"] not in (*TIERS, WAITING):
            st["mode"] = SUBSCRIPTION
        return st

    def _save(self) -> None:
        self.version += 1
        path = self.path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True))
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except OSError as e:                # the count is a record; a full disk is never why a call fails
            log.warning("model fallback state not saved: %s", e)

    # ---- what is available
    @staticmethod
    def enabled() -> bool:
        return not Switch.off_because()

    @staticmethod
    def off_because() -> str:
        """Why the switch is off on this host ("" when it is on)."""
        from .backends import model_auth
        if model_auth() == "api":
            return "RH_MODEL_AUTH=api: provider keys are the primary"
        if not anthropic_key() and not openai_key():
            return "no fallback key is set (ANTHROPIC_FALLBACK_API_KEY, OPENAI_FALLBACK_API_KEY)"
        return ""

    def configured(self, tier: str) -> bool:
        return tier == SUBSCRIPTION or (tier == ANTHROPIC and bool(anthropic_key())) or (tier == OPENAI and bool(openai_key()))

    def usable(self, tier: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if not self.configured(tier):
            return False
        if tier == SUBSCRIPTION:
            return True                     # the way back to it is a probe that succeeds (`probe`), never a guess
        b = self.state["blocked"].get(tier)
        return not b or now >= float(b.get("until") or 0)

    def mode(self) -> str:
        """The tier new work starts on. Also starts a probe of the subscription when one is due."""
        with self.lock:
            if not self.enabled():
                return SUBSCRIPTION
            m = self.state["mode"]
            if m != SUBSCRIPTION and (m == WAITING or not self.usable(m)):
                m = self._first_usable(after=SUBSCRIPTION) or WAITING
                if m != self.state["mode"]:
                    self._switch(m, "the tier in use is no longer available")
                    self._save()
        self.maybe_probe()
        return m

    def _first_usable(self, after: str | None = None) -> str | None:
        start = TIERS.index(after) + 1 if after in TIERS else 0
        return next((t for t in TIERS[start:] if self.usable(t)), None)

    def claude_mode(self) -> str:
        """A tier the Claude CLI can run on now, or ModelUnavailable."""
        m = self.mode()
        if m in CLAUDE_TIERS:
            return m
        raise _unavailable("the Claude subscription has reached its usage limit and no Anthropic API key is available"
                               if self.enabled() else "no Claude login is available")

    # ---- what happened
    def _switch(self, to: str, reason: str) -> None:
        frm = self.state["mode"]
        if frm == to:
            return
        now = time.time()
        ev = {"at": now, "from": frm, "to": to, "reason": reason[:200]}
        self.state.update(mode=to, since=now, last_switch=ev)
        self.state["history"] = (self.state["history"] + [ev])[-HISTORY:]
        if to != SUBSCRIPTION:
            self._schedule_probe(now)
        else:
            self.state["next_probe"] = None
        log.warning("model access: %s -> %s (%s)", frm, to, reason)

    def _schedule_probe(self, now: float) -> None:
        every = max(60.0, _env_float("RH_MODEL_PROBE_S", 300))
        until = self.state["subscription"].get("blocked_until")
        at = now + every
        if until and float(until) > at:
            at = min(float(until) + 30, now + 6 * every)       # after the reported reset, and never longer than 6 periods apart
        self.state["next_probe"] = at

    def limit_hit(self, tier: str, kind: str, detail: str = "", resets_at: float | None = None) -> str | None:
        """`tier` refused a call (`classify`). Moves the host on and returns the tier to use now, None when none is left."""
        with self.lock:
            now = time.time()
            if tier == SUBSCRIPTION:
                sub = self.state["subscription"]
                sub.update(status="limited" if kind == "limit" else "signed out", last_limit=now,
                           blocked_until=resets_at if resets_at and resets_at > now else now)
            else:
                self.state["blocked"][tier] = {"kind": kind, "at": now, "until": now + KEY_RETRY_S, "detail": detail[:200]}
            nxt = self._first_usable(after=tier)
            why = {"limit": "usage limit reached", "login": "the subscription login stopped working",
                   "credit": "the key has no credit left", "key": "the key was refused"}.get(kind, kind)
            if self.state["mode"] == tier:      # not when another call already moved the host on, or back (a late refusal)
                self._switch(nxt or WAITING, f"{LABELS.get(tier, tier)}: {why}")
            elif self.state["mode"] != SUBSCRIPTION:
                self._schedule_probe(now)
            self._save()
            return nxt

    def ok(self, tier: str, started: float | None = None) -> None:
        """A call on `tier` succeeded. On the subscription that ends a fallback, unless the call had started before the
        limit was seen (a long call that was already through)."""
        if tier != SUBSCRIPTION:
            return
        with self.lock:
            sub = self.state["subscription"]
            if started is not None and sub.get("last_limit") and float(started) < float(sub["last_limit"]):
                return
            changed = sub.get("status") != "ok" or self.state["mode"] != SUBSCRIPTION
            sub.update(status="ok", last_ok=time.time(), blocked_until=None)
            if self.state["mode"] != SUBSCRIPTION and self.enabled():
                self._switch(SUBSCRIPTION, "the subscription answers again")
            if changed:
                self._save()

    def meter(self, info: dict) -> None:
        """Claude Code's rate-limit event (`rate_limit_event.rate_limit_info`): how much of the plan's windows is used."""
        if not isinstance(info, dict):
            return
        with self.lock:
            sub = self.state["subscription"]
            windows = info.get("unifiedWindows") if isinstance(info.get("unifiedWindows"), dict) else {}
            for name in ("five_hour", "seven_day"):
                w = windows.get(name)
                if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)) and math.isfinite(w["utilization"]):
                    sub[name] = {"utilization": float(w["utilization"]), "resets_at": w.get("resetsAt")}
            status = str(info.get("status") or "")
            sub["overage"] = {"status": info.get("overageStatus"), "using": bool(info.get("isUsingOverage"))}
            sub["measured_at"] = time.time()
            if refused(info):
                sub["status"] = "limited"
                if isinstance(info.get("resetsAt"), (int, float)):
                    sub["blocked_until"] = float(info["resetsAt"])
            elif status:
                sub["status"] = "warning" if status == "allowed_warning" else "ok"
            self._save()

    def spend(self, tier: str, usage: dict | None, cost_usd: float | None = None, model: str = "") -> None:
        """Count one call made on a key: its tokens and its cost (Claude Code's own figure when given, else estimated)."""
        if tier not in (ANTHROPIC, OPENAI):
            return
        u = usage if isinstance(usage, dict) else {}
        n = lambda *ks: int(sum(float(u.get(k) or 0) for k in ks if isinstance(u.get(k), (int, float))))
        norm = {"input_tokens": n("input_tokens", "prompt_tokens"), "output_tokens": n("output_tokens", "completion_tokens"),
                "cache_read_input_tokens": n("cache_read_input_tokens"), "cache_creation_input_tokens": n("cache_creation_input_tokens")}
        est = estimate_usd(model or ("gpt" if tier == OPENAI else "opus"), norm)
        with self.lock:
            sp = self.state["spend"][tier]
            now = time.time()
            sp["calls"] += 1
            sp["input_tokens"] += norm["input_tokens"]
            sp["output_tokens"] += norm["output_tokens"]
            sp["cache_read_tokens"] += norm["cache_read_input_tokens"]
            sp["cache_write_tokens"] += norm["cache_creation_input_tokens"]
            reported = float(cost_usd) if isinstance(cost_usd, (int, float)) and cost_usd >= 0 else None
            sp["cost_usd"] = round(sp["cost_usd"] + (reported if reported is not None else est), 6)
            sp["estimated_usd"] = round(sp["estimated_usd"] + (0.0 if reported is not None else est), 6)
            sp["first"] = sp["first"] or now
            sp["last"] = now
            key = (model or "unknown")[:60]
            bm = sp["by_model"].setdefault(key, {"calls": 0, "cost_usd": 0.0})
            bm["calls"] += 1
            bm["cost_usd"] = round(bm["cost_usd"] + (reported if reported is not None else est), 6)
            self._save()

    # ---- the probe
    def probe_due(self, now: float | None = None, meter: bool = False) -> bool:
        """A probe is due: on a fallback tier, when its time came; on the subscription only with `meter` (the executor's
        status loop keeps the dashboard's usage meter fresh: one tiny call every RH_MODEL_METER_S at most)."""
        now = time.time() if now is None else now
        with self.lock:
            if not self.enabled() or self.prober is None or self.probing:
                return False
            if self.state["mode"] == SUBSCRIPTION:
                if not meter:
                    return False
                every = _env_float("RH_MODEL_METER_S", 1800)
                last = self.state["subscription"].get("measured_at") or 0
                tried = (self.state.get("last_probe") or {}).get("at") or 0
                return every > 0 and now - max(float(last), float(tried)) >= every
            nxt = self.state.get("next_probe")
            return nxt is None or now >= float(nxt)

    def maybe_probe(self, meter: bool = False) -> bool:
        if not self.probe_due(meter=meter):
            return False
        with self.lock:
            if self.probing:
                return False
            self.probing = True
        threading.Thread(target=self.probe, daemon=True, name="model-probe").start()
        return True

    def probe(self) -> bool:
        """Ask the subscription once, now. True when it answered (and the host is back on it)."""
        with self.lock:
            self.probing = True
        started = time.time()
        ok, detail, info = False, "", None
        try:
            ok, detail, info = self.prober() if self.prober else (False, "no prober", None)
        except Exception as e:              # a probe never takes the host down
            ok, detail = False, f"{type(e).__name__}: {e}"[:200]
        finally:
            with self.lock:
                self.probing = False
        with self.lock:
            now = time.time()
            self.state["last_probe"] = {"at": now, "ok": bool(ok), "detail": str(detail)[:200]}
            if info:
                self.meter(info)
            if ok:
                self.ok(SUBSCRIPTION, started)     # not when a limit was seen while the probe was out
            else:
                kind = "limit" if refused(info) else classify(str(detail), SUBSCRIPTION)
                if self.state["mode"] == SUBSCRIPTION and kind:
                    self.limit_hit(SUBSCRIPTION, kind, str(detail), reset_epoch(detail) or (info or {}).get("resetsAt"))
                elif self.state["mode"] != SUBSCRIPTION:
                    self._schedule_probe(now)
            self._save()
        return bool(ok)

    # ---- what the dashboard shows
    def snapshot(self) -> dict:
        with self.lock:
            st = json.loads(json.dumps(self.state))
        mode = st["mode"] if self.enabled() else SUBSCRIPTION
        api = not self.enabled() and "RH_MODEL_AUTH" in self.off_because()
        return {"mode": mode, "label": "Provider API keys (RH_MODEL_AUTH=api)" if api else LABELS.get(mode, mode),
                "fallback_enabled": self.enabled(), "fallback_off": self.off_because(), "since": st["since"], "last_switch": st["last_switch"],
                "history": st["history"][-10:], "subscription": st["subscription"], "blocked": st["blocked"],
                "spend": st["spend"], "next_probe": st["next_probe"], "last_probe": st["last_probe"],
                "keys": {"anthropic": bool(anthropic_key()), "openai": bool(openai_key())},
                "openai_model": openai_model() if openai_key() else None, "reported_at": time.time()}


SWITCH = Switch()


def openai_chat(prompt: str, timeout: int = 240, post=None) -> str:
    """One answer from OpenAI's chat completions API on the fallback key: no tools, no files. Counts its cost."""
    key, model = openai_key(), openai_model()
    if not key:
        raise _unavailable("no OpenAI key is configured")
    if post is None:
        import requests
        post = requests.post
    try:
        r = post("https://api.openai.com/v1/chat/completions", timeout=timeout,
                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                 json={"model": model, "messages": [{"role": "user", "content": prompt}]})
    except Exception as e:                  # the key is in the request's headers, never in what is raised
        raise RuntimeError(f"OpenAI could not be reached ({type(e).__name__})") from None
    try:
        body = r.json()
    except ValueError:
        body = {}
    if getattr(r, "status_code", 500) >= 400:
        msg = str(((body.get("error") or {}) if isinstance(body, dict) else {}).get("message") or f"status {r.status_code}")
        kind = classify(msg + " " + str(((body.get("error") or {}) if isinstance(body, dict) else {}).get("code") or ""), OPENAI) \
            or ("key" if r.status_code in (401, 403) else None)
        if kind:                            # only the kind and the status: OpenAI's message can quote part of the key
            raise LimitHit(kind, f"OpenAI answered {r.status_code}")
        raise RuntimeError(f"OpenAI answered {r.status_code}")
    SWITCH.spend(OPENAI, body.get("usage") or {}, None, str(body.get("model") or model))
    try:
        return str(body["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("OpenAI returned no answer") from None
