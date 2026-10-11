"""Credits: the paywall model, with a stub in place of a payment processor.

Users pay for compute. 1 credit = 1 US cent. A run is priced as
    agent fee (the model tokens that plan, code and write)  +  compute time x rate for the hardware.
Before a run starts the estimate is put on hold; when it ends the hold is released and the actual
usage is charged: compute for the time used, and the agent fee once the author agent has been at
work for more than a minute (see `actual`), whether the run then finishes, fails or is stopped.

Nothing here talks to a real payment processor. `TestCheckout` adds credits instantly and marks
the ledger row `purchase_test`. To go live, implement `Checkout` against a processor (create a
checkout session, credit the ledger from the signed webhook) and leave everything else unchanged.
"""
from __future__ import annotations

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
# credits for the agent's model usage per run, by study size
AGENT_FEE = {"quick": 150, "full": 2500}

PACKS = [
    {"id": "starter", "usd": 10, "credits": 1000, "note": "about 5 quick studies"},
    {"id": "lab", "usd": 50, "credits": 5500, "note": "10% bonus"},
    {"id": "group", "usd": 200, "credits": 24000, "note": "20% bonus, for GPU runs"},
]


def estimate(profile: str = "quick", hardware: str = "cpu", minutes: float = 30) -> dict:
    rate = COMPUTE_RATES.get(hardware, COMPUTE_RATES["cpu"])["credits_per_hour"]
    compute = max(1, round(rate * minutes / 60))
    fee = AGENT_FEE.get(profile, AGENT_FEE["quick"])
    return {"profile": profile, "hardware": hardware, "minutes": minutes, "research_fee": fee, "compute": compute,
            "total": fee + compute, "usd": round((fee + compute) * CENTS_PER_CREDIT / 100, 2)}


FEE_GRACE_S = 60       # the author agent's first minute is free: a run stopped (or broken) that early pays compute only


def actual(profile: str, hardware: str, seconds: float, completed: bool = True, agent_seconds: float = 0.0) -> int:
    """What a run costs: compute for the time it held the machine, plus the agent fee once the author
    agent has really been at work, that is when it delivered a study (`completed`) or had worked for more
    than FEE_GRACE_S seconds (`agent_seconds`) when the run was stopped, timed out or broke down. The
    fee stands for model usage, and that is spent whether or not the run reaches its end: stopping a run
    just before it finishes is not a way to have the work for the price of the machine time. A run
    cancelled while queued, during repository set-up or in the agent's first minute pays no fee."""
    rate = COMPUTE_RATES.get(hardware, COMPUTE_RATES["cpu"])["credits_per_hour"]
    fee_due = completed or float(agent_seconds or 0) > FEE_GRACE_S
    return (AGENT_FEE.get(profile, AGENT_FEE["quick"]) if fee_due else 0) + max(1, round(rate * seconds / 3600))


class InsufficientCredits(Exception):
    def __init__(self, balance: int, needed: int):
        super().__init__(f"balance {balance} < needed {needed}")
        self.balance, self.needed = balance, needed


class Ledger:
    def __init__(self, db: DB):
        self.db = db

    def balance(self, user_id: int) -> int:
        row = self.db.one("SELECT COALESCE(SUM(delta), 0) AS b FROM ledger WHERE user_id=?", (user_id,))
        return int(row["b"])

    def add(self, user_id: int, delta: int, kind: str, project_id: str | None = None, note: str = "") -> None:
        self.db.run("INSERT INTO ledger(user_id, ts, delta, kind, project_id, note) VALUES (?,?,?,?,?,?)",
                    (user_id, now(), int(delta), kind, project_id, note))

    def grant_signup(self, user_id: int, credits: int) -> None:
        if credits > 0 and not self.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND kind='grant'", (user_id,)):
            self.add(user_id, credits, "grant", note="welcome credits")

    def hold(self, user_id: int, project_id: str, credits: int) -> None:
        bal = self.balance(user_id)
        if bal < credits:
            raise InsufficientCredits(bal, credits)
        self.add(user_id, -credits, "hold", project_id, "estimate held while the run is in progress")

    def settle(self, user_id: int, project_id: str, used: int) -> int:
        """Release this project's outstanding hold and charge what was used (never more than was held)."""
        # one transaction: two settlements of one project at once (a Stop and the run's own end) cannot both
        # read the same outstanding hold and both release it
        with self.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                row = c.execute("SELECT COALESCE(SUM(delta), 0) AS h FROM ledger WHERE project_id=? AND kind IN ('hold','release')",
                                (project_id,)).fetchone()
                held = -int(row["h"])
                if held <= 0:
                    c.execute("COMMIT")
                    return 0
                charge = min(max(0, int(used)), held)
                insert = "INSERT INTO ledger(user_id, ts, delta, kind, project_id, note) VALUES (?,?,?,?,?,?)"
                c.execute(insert, (user_id, now(), held, "release", project_id, "hold released"))
                if charge:
                    c.execute(insert, (user_id, now(), -charge, "charge", project_id, "run usage"))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return charge

    def history(self, user_id: int, limit: int = 50) -> list[dict]:
        return self.db.all("SELECT ts, delta, kind, project_id, note FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit))


@dataclass
class CheckoutResult:
    ok: bool
    credits: int = 0
    message: str = ""
    test_mode: bool = True


class TestCheckout:
    """Stand-in for a payment processor. No card, no charge: it just credits the account."""
    __test__ = False  # not a pytest class

    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def buy(self, user_id: int, pack_id: str) -> CheckoutResult:
        pack = next((p for p in PACKS if p["id"] == pack_id), None)
        if not pack:
            return CheckoutResult(False, message="Unknown credit pack.")
        self.ledger.add(user_id, pack["credits"], "purchase_test", note=f"test purchase: {pack['id']} (${pack['usd']}, not charged)")
        return CheckoutResult(True, pack["credits"], "Test mode: credits added, no card charged.")
