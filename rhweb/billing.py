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

Nothing here talks to a real payment processor. `TestCheckout` adds credits instantly and marks
the ledger row `purchase_test`. To go live, implement `Checkout` against a processor (create a
checkout session, credit the ledger from the signed webhook) and leave everything else unchanged:
see `StripeCheckout` below, a marked TODO that waits for the owner's approval.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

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
_GPU_WORD = re.compile(r"\b(gpu|cuda|t4|l4|a100|h100)\b")


def hardware_key(hardware) -> str:
    """The row of COMPUTE_RATES a brief's `hardware` means. A brief is written by the agent, so the word
    is not trusted to be one of ours: anything that names a GPU is a GPU (never priced as CPU)."""
    h = str(hardware or "cpu").strip().lower()
    if h in COMPUTE_RATES:
        return h
    if h.startswith("cpu"):
        return "cpu"
    return DEFAULT_GPU if _GPU_WORD.search(h) else "cpu"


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

    def grant_signup(self, user_id: int, credits: int) -> None:
        if credits > 0 and not self.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND kind='grant'", (user_id,)):
            self.add(user_id, credits, "grant", note="welcome credits")

    def hold(self, user_id: int, project_id: str, credits: int, paid_only: bool = False) -> None:
        """Put the estimate on hold: free credits first, then paid ones. `paid_only` (a GPU study) takes it
        from paid credits alone. Raises InsufficientCredits and holds nothing when there is not enough."""
        credits = max(0, int(credits))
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


class Checkout(Protocol):
    """What the site needs from a payment processor. Credits bought go to the paid pool (kind `purchase`)."""

    def buy(self, user_id: int, pack_id: str) -> CheckoutResult: ...


class StripeCheckout:
    """TODO(owner approval needed): card payments. NOT implemented and not wired to anything.

    Nothing may be built or switched on here until Mihir has said yes: it takes a Stripe account in his
    name, bank details, a refund policy and the prices in PACKS confirmed. When that is decided:
      1. buy(): create a Stripe Checkout Session for the pack and return its URL (no credits yet).
      2. A webhook route verifies Stripe's signature and, on `checkout.session.completed`, writes one
         ledger row: kind `purchase`, pool paid, note = the session id (unique: a replayed event adds nothing).
      3. Refunds are negative `purchase` rows. The ledger stays append-only.
    Until then the site uses TestCheckout, which charges no one."""

    def __init__(self, ledger: "Ledger"):
        self.ledger = ledger

    def buy(self, user_id: int, pack_id: str) -> CheckoutResult:
        return CheckoutResult(False, message="Card payments are not connected yet.", test_mode=False)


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
