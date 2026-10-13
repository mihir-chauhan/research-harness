"""Credits: the paywall model, with a stub in place of a payment processor.

Users pay for compute. 1 credit = 1 US cent. A run is priced as
    agent fee (the model tokens that plan, code and write)  +  compute time x rate for the hardware.
Before a run starts the estimate is put on hold; when it ends the hold is released and the actual
usage is charged: compute for the time used, and the agent fee once the author agent has been at
work for more than a minute (see `actual`), whether the run then finishes, fails or is stopped.

Two kinds of credits, kept apart in the ledger's `pool` column:
    free   the welcome allowance and the owner's grants. They pay for basic CPU studies only.
    paid   credits that were bought (or granted as paid by the owner). They pay for anything.
A CPU study spends free credits first and paid credits after; a GPU study is held against paid
credits alone, so the free allowance can never rent a GPU (`study_class`, `Ledger.hold`). GPU studies
are also closed altogether until a GPU host is connected (rhweb/compute.py).

Buying credits: `StripeCheckout` (Stripe's hosted Checkout page and a signed webhook) when the Stripe keys
are in the environment, in test mode unless live is switched on. Without keys `TestCheckout` adds credits
instantly, charges no one, and marks the ledger row `purchase_test`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass

from .db import DB, now

CENTS_PER_CREDIT = 1

# credits per hour of the machine a run occupies (illustrative cost-plus prices, not quotes)
COMPUTE_RATES = {
    "cpu":      {"label": "CPU (8 vCPU)", "credits_per_hour": 20},
    "gpu-t4":   {"label": "GPU T4 16 GB", "credits_per_hour": 60},
    "gpu-l4":   {"label": "GPU L4 24 GB", "credits_per_hour": 100},
    "gpu-a100": {"label": "GPU A100 80 GB", "credits_per_hour": 280},
    "gpu-h100": {"label": "GPU H100 80 GB", "credits_per_hour": 450},
}
DEFAULT_GPU = "gpu-t4"      # a brief that says "gpu" without a tier is priced as the entry tier
_GPU_WORD = re.compile(r"\b(gpus?|cuda|nvidia|tesla|[rg]tx\s?\d{0,4}|t4|l4|v100|a10g?|a100|h100)\b")


def hardware_key(hardware) -> str:
    """The row of COMPUTE_RATES a brief's `hardware` means. A brief is written by the agent, so the word
    is not trusted to be one of ours: anything that names a GPU is a GPU (never priced as CPU)."""
    h = str(hardware or "cpu").strip().lower()
    if h in COMPUTE_RATES:
        return h
    return DEFAULT_GPU if _GPU_WORD.search(h) else "cpu"       # "cpu + 1 gpu" is a GPU study


def study_class(hardware) -> str:
    """cpu-basic: a study on the platform's own CPU machine, which free credits cover.
    gpu: a study that needs a rented GPU, which only paid credits cover."""
    return "cpu-basic" if hardware_key(hardware) == "cpu" else "gpu"


# credits for the agent's model usage per run, by study size
AGENT_FEE = {"quick": 150, "full": 2500}

PACKS = [
    {"id": "starter", "usd": 10, "credits": 1000, "note": "about 5 quick studies"},
    {"id": "lab", "usd": 50, "credits": 5500, "note": "10% bonus"},
    {"id": "group", "usd": 200, "credits": 24000, "note": "20% bonus, for GPU runs"},
]


def estimate(profile: str = "quick", hardware: str = "cpu", minutes: float = 30) -> dict:
    hardware = hardware_key(hardware)
    rate = COMPUTE_RATES[hardware]["credits_per_hour"]
    compute = max(1, round(rate * minutes / 60))
    fee = AGENT_FEE.get(profile, AGENT_FEE["quick"])
    return {"profile": profile, "hardware": hardware, "hardware_label": COMPUTE_RATES[hardware]["label"],
            "study_class": study_class(hardware), "minutes": minutes, "research_fee": fee, "compute": compute,
            "total": fee + compute, "usd": round((fee + compute) * CENTS_PER_CREDIT / 100, 2)}


FEE_GRACE_S = 60       # the author agent's first minute is free: a run stopped (or broken) that early pays compute only


def actual(profile: str, hardware: str, seconds: float, completed: bool = True, agent_seconds: float = 0.0) -> int:
    """What a run costs: compute for the time it held the machine, plus the agent fee once the author
    agent has really been at work, that is when it delivered a study (`completed`) or had worked for more
    than FEE_GRACE_S seconds (`agent_seconds`) when the run was stopped, timed out or broke down. The
    fee stands for model usage, and that is spent whether or not the run reaches its end: stopping a run
    just before it finishes is not a way to have the work for the price of the machine time. A run
    cancelled while queued, during repository set-up or in the agent's first minute pays no fee."""
    rate = COMPUTE_RATES[hardware_key(hardware)]["credits_per_hour"]
    fee_due = completed or float(agent_seconds or 0) > FEE_GRACE_S
    return (AGENT_FEE.get(profile, AGENT_FEE["quick"]) if fee_due else 0) + max(1, round(rate * seconds / 3600))


class InsufficientCredits(Exception):
    """`balance` is what could have paid for the run: paid credits alone when `paid_only` (a GPU study)."""

    def __init__(self, balance: int, needed: int, paid_only: bool = False):
        super().__init__(f"balance {balance} < needed {needed}" + (" (paid credits only)" if paid_only else ""))
        self.balance, self.needed, self.paid_only = balance, needed, paid_only

    def message(self, what: str = "This run") -> str:
        """The sentence the person reads."""
        if self.paid_only:
            return (f"{what} is a GPU study, and GPU time is paid for with purchased credits: it needs {self.needed} "
                    f"and you have {self.balance} purchased. Your free credits cover CPU studies only. Add credits to start it.")
        return f"{what} needs {self.needed} credits and you have {self.balance}. Add credits to start it."


FREE, PAID = "free", "paid"
PAID_KINDS = ("purchase", "purchase_test", "grant_paid")
# the pool of a ledger row; rows written before the column existed have none and are read by their kind
_POOL = "COALESCE(pool, CASE WHEN kind IN ('purchase','purchase_test','grant_paid') THEN 'paid' ELSE 'free' END)"
_INSERT = "INSERT INTO ledger(user_id, ts, delta, kind, project_id, note, pool) VALUES (?,?,?,?,?,?,?)"


class Ledger:
    def __init__(self, db: DB):
        self.db = db

    @staticmethod
    def _balances(c, user_id: int) -> dict:
        raw = {r["p"]: int(r["b"]) for r in c.execute(f"SELECT {_POOL} AS p, COALESCE(SUM(delta), 0) AS b FROM ledger WHERE user_id=? GROUP BY p", (user_id,))}
        total = raw.get(FREE, 0) + raw.get(PAID, 0)
        # spending recorded before the pools existed sits in the free pool and may have used bought credits:
        # what is left of the paid pool is then never more than what is left in all
        paid = max(0, min(raw.get(PAID, 0), total))
        return {"free": total - paid, "paid": paid, "total": total}

    def balances(self, user_id: int) -> dict:
        """{"free", "paid", "total"}: what is left of each kind of credit, holds taken off."""
        with self.db.conn() as c:
            return self._balances(c, user_id)

    def balance(self, user_id: int) -> int:
        return self.balances(user_id)["total"]

    def add(self, user_id: int, delta: int, kind: str, project_id: str | None = None, note: str = "", pool: str | None = None) -> None:
        pool = pool or (PAID if kind in PAID_KINDS else FREE)
        if pool not in (FREE, PAID):
            raise ValueError(f"unknown credit pool: {pool}")
        self.db.run(_INSERT, (user_id, now(), int(delta), kind, project_id, note, pool))

    def grant(self, user_id: int, credits: int, paid: bool = False, note: str = "") -> None:
        """The owner gives (or, with a negative number, takes back) credits. Free credits pay for CPU studies;
        `paid` puts them in the paid pool, which also opens GPU studies, e.g. for someone who paid another way."""
        self.add(user_id, credits, "grant_paid" if paid else "grant", note=note or "granted by the owner")

    def purchase(self, user_id: int, credits: int, ref: str, note: str = "") -> bool:
        """Paid credits for a payment the processor confirmed. `ref` names the payment and is unique in the
        ledger: the same payment reported twice adds credits once. True when this call added them."""
        return self.db.changed("INSERT OR IGNORE INTO ledger(user_id, ts, delta, kind, project_id, note, pool, ref) VALUES (?,?,?,?,?,?,?,?)",
                               (user_id, now(), int(credits), "purchase", None, note, PAID, ref)) == 1

    def grant_signup(self, user_id: int, credits: int) -> None:
        if credits > 0 and not self.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND kind='grant'", (user_id,)):
            self.add(user_id, credits, "grant", note="welcome credits")

    def hold(self, user_id: int, project_id: str, credits: int, paid_only: bool = False) -> None:
        """Put the estimate on hold: free credits first, then paid ones. `paid_only` (a GPU study) takes it
        from paid credits alone. Raises InsufficientCredits and holds nothing when there is not enough."""
        credits = max(0, int(credits))
        if paid_only and not credits:       # a GPU run with no price would be a GPU run on no paid credits
            raise InsufficientCredits(0, 1, True)
        with self.db.conn() as c:           # one transaction: two holds at once cannot both spend the same balance
            c.execute("BEGIN IMMEDIATE")
            try:
                bal = self._balances(c, user_id)
                available = bal["paid"] if paid_only else bal["total"]
                if available < credits:
                    raise InsufficientCredits(available, credits, paid_only)
                from_free = 0 if paid_only else min(max(0, bal["free"]), credits)
                note = "estimate held while the run is in progress"
                if from_free or credits == from_free:
                    c.execute(_INSERT, (user_id, now(), -from_free, "hold", project_id, note, FREE))
                if credits - from_free:
                    c.execute(_INSERT, (user_id, now(), -(credits - from_free), "hold", project_id, note, PAID))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise

    def settle(self, user_id: int, project_id: str, used: int) -> int:
        """Release this project's outstanding hold and charge what was used (never more than was held).
        The charge comes out of the pools the hold was taken from, free credits first."""
        # one transaction: two settlements of one project at once (a Stop and the run's own end) cannot both
        # read the same outstanding hold and both release it
        with self.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                rows = c.execute(f"SELECT {_POOL} AS p, COALESCE(SUM(delta), 0) AS h FROM ledger WHERE project_id=? "
                                 "AND kind IN ('hold','release') GROUP BY p", (project_id,)).fetchall()
                held = {r["p"]: max(0, -int(r["h"])) for r in rows}
                total = sum(held.values())
                if total <= 0:
                    c.execute("COMMIT")
                    return 0
                charge = min(max(0, int(used)), total)
                from_free = min(charge, held.get(FREE, 0))
                for pool in (FREE, PAID):
                    if held.get(pool):
                        c.execute(_INSERT, (user_id, now(), held[pool], "release", project_id, "hold released", pool))
                for pool, part in ((FREE, from_free), (PAID, charge - from_free)):
                    if part:
                        c.execute(_INSERT, (user_id, now(), -part, "charge", project_id, "run usage", pool))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return charge

    def history(self, user_id: int, limit: int = 50) -> list[dict]:
        return self.db.all(f"SELECT ts, delta, kind, project_id, note, {_POOL} AS pool FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit))


@dataclass
class CheckoutResult:
    ok: bool
    credits: int = 0
    message: str = ""
    test_mode: bool = True


class PaymentError(Exception):
    """The processor could not be reached or refused; or a webhook that is not what it claims to be."""


STRIPE_SESSIONS = "https://api.stripe.com/v1/checkout/sessions"
STRIPE_TOLERANCE_S = 300        # a signed event older than this is refused (a recorded one played again)
_PAID_EVENTS = ("checkout.session.completed", "checkout.session.async_payment_succeeded")


class StripeCheckout:
    """Credit packs bought on Stripe's hosted Checkout page (docs/BILLING.md has the owner's set-up steps).

    The card is typed on Stripe's page: no card data reaches this server. `start` asks Stripe for a Checkout
    Session and returns its address; it gives no credits. Credits are written only by `fulfil`, from an event
    whose signature `verify` has checked with the webhook secret, once per session (the ledger's unique `ref`),
    and only when the amount Stripe says was paid is the pack's price. Keys come from the environment
    (RH_STRIPE_SECRET_KEY, RH_STRIPE_WEBHOOK_SECRET). A live key does nothing unless RH_STRIPE_LIVE=1: test
    mode is the default. Nothing here stores a key or a card."""

    def __init__(self, ledger: "Ledger", secret_key: str = "", webhook_secret: str = "", allow_live: bool = False, post=None):
        self.ledger, self.secret_key, self.webhook_secret, self.allow_live = ledger, secret_key or "", webhook_secret or "", allow_live
        self._post = post

    @property
    def live(self) -> bool:
        return not self.secret_key.startswith(("sk_test_", "rk_test_"))

    @property
    def ready(self) -> bool:
        return bool(self.secret_key and self.webhook_secret) and (self.allow_live or not self.live)

    def start(self, user_id: int, pack_id: str, base_url: str) -> str:
        """The address of a Checkout page for this pack. Raises PaymentError; nothing is credited here."""
        pack = next((p for p in PACKS if p["id"] == pack_id), None)
        if not pack:
            raise PaymentError("Unknown credit pack.")
        if not self.ready:
            raise PaymentError("Card payments are not connected yet.")
        form = {"mode": "payment", "client_reference_id": str(user_id),
                "success_url": f"{base_url}/credits?paid=1", "cancel_url": f"{base_url}/credits?paid=0",
                "line_items[0][quantity]": "1", "line_items[0][price_data][currency]": "usd",
                "line_items[0][price_data][unit_amount]": str(pack["usd"] * 100),
                "line_items[0][price_data][product_data][name]": f"{pack['credits']} compute credits ({pack['id']} pack)",
                "metadata[user_id]": str(user_id), "metadata[pack]": pack["id"]}
        try:
            if self._post is not None:
                status, body = self._post(STRIPE_SESSIONS, form, self.secret_key)
            else:
                import requests
                r = requests.post(STRIPE_SESSIONS, data=form, auth=(self.secret_key, ""), timeout=20)
                status, body = r.status_code, r.json()
        except Exception as e:                  # never the key, never the processor's own text, in what a person reads
            raise PaymentError(f"The payment page could not be reached ({type(e).__name__}).") from None
        url = str((body or {}).get("url") or "") if status == 200 else ""
        if not url.startswith("https://checkout.stripe.com/"):
            raise PaymentError("The payment page could not be opened.")
        return url

    def verify(self, payload: bytes, header: str, at: float | None = None) -> dict:
        """The event in a webhook request, once its `Stripe-Signature` header has been checked against the
        webhook secret (HMAC-SHA256 over "<timestamp>.<body>") and its timestamp is recent. Raises PaymentError."""
        if not self.webhook_secret:
            raise PaymentError("no webhook secret")
        parts = [p.split("=", 1) for p in str(header or "").split(",") if "=" in p]
        stamp = next((v for k, v in parts if k.strip() == "t"), "")
        given = [v.strip() for k, v in parts if k.strip() == "v1"]
        if not stamp.isdigit() or not given:
            raise PaymentError("no signature")
        want = hmac.new(self.webhook_secret.encode(), stamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(want, g) for g in given):
            raise PaymentError("bad signature")
        if abs((time.time() if at is None else at) - int(stamp)) > STRIPE_TOLERANCE_S:
            raise PaymentError("stale event")
        try:
            event = json.loads(payload)
        except ValueError:
            raise PaymentError("not JSON") from None
        if not isinstance(event, dict):
            raise PaymentError("not an event")
        return event

    def fulfil(self, event: dict) -> int:
        """Credits added for a verified event: the pack's, once per Checkout Session, or 0 when the event is not
        a paid purchase of one of our packs at its price (another event type, an unpaid session, a mode or an
        amount that does not match, an unknown account) or was already counted."""
        obj = (event.get("data") or {}).get("object") or {}
        meta = obj.get("metadata") or {}
        pack = next((p for p in PACKS if p["id"] == meta.get("pack")), None)
        if (event.get("type") not in _PAID_EVENTS or obj.get("payment_status") != "paid" or obj.get("mode") != "payment"
                or bool(event.get("livemode")) != self.live or not pack
                or obj.get("amount_total") != pack["usd"] * 100 or str(obj.get("currency")).lower() != "usd"
                or not str(meta.get("user_id") or "").isdigit() or not str(obj.get("id") or "").startswith("cs_")):
            return 0
        user_id = int(meta["user_id"])
        if not self.ledger.db.one("SELECT 1 AS x FROM users WHERE id=?", (user_id,)):
            return 0
        added = self.ledger.purchase(user_id, pack["credits"], ref=f"stripe:{obj['id']}",
                                     note=f"{pack['id']} pack (${pack['usd']}) by card" + ("" if self.live else ", Stripe test mode"))
        return pack["credits"] if added else 0


class TestCheckout:
    """Stand-in for a payment processor. No card, no charge: it just credits the account (paid pool)."""
    __test__ = False  # not a pytest class

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def buy(self, user_id: int, pack_id: str) -> CheckoutResult:
        pack = next((p for p in PACKS if p["id"] == pack_id), None)
        if not pack:
            return CheckoutResult(False, message="Unknown credit pack.")
        self.ledger.add(user_id, pack["credits"], "purchase_test", note=f"test purchase: {pack['id']} (${pack['usd']}, not charged)")
        return CheckoutResult(True, pack["credits"], "Test mode: credits added, no card charged.")
