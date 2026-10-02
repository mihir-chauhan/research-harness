"""Credits: the paywall model, with a stub in place of a payment processor.

Users pay for compute. 1 credit = 1 US cent. A run is priced as
    agent fee (the model tokens that plan, code and write)  +  compute time x rate for the hardware.
Before a run starts the estimate is put on hold; when it ends the hold is released and the actual
usage is charged, so a failed or cancelled run costs only what it used.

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
    return {"profile": profile, "hardware": hardware, "minutes": minutes, "agent_fee": fee, "compute": compute,
            "total": fee + compute, "usd": round((fee + compute) * CENTS_PER_CREDIT / 100, 2)}


def actual(profile: str, hardware: str, seconds: float, completed: bool = True) -> int:
    """What a run costs. The agent fee is owed only for a run that reached its final checks; a run
    that was stopped or broke down on the way pays for the compute it used."""
    rate = COMPUTE_RATES.get(hardware, COMPUTE_RATES["cpu"])["credits_per_hour"]
    return (AGENT_FEE.get(profile, AGENT_FEE["quick"]) if completed else 0) + max(1, round(rate * seconds / 3600))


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
        row = self.db.one("SELECT COALESCE(SUM(delta), 0) AS h FROM ledger WHERE project_id=? AND kind IN ('hold','release')", (project_id,))
        held = -int(row["h"])
        if held <= 0:
            return 0
        charge = min(max(0, int(used)), held)
        self.add(user_id, held, "release", project_id, "hold released")
        if charge:
            self.add(user_id, -charge, "charge", project_id, "run usage")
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
