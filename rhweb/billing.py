"""Credits: the paywall model, with a stub in place of a payment processor.

Users pay for what a run really uses. 1 credit = 1 US cent. A run is charged
    model usage (the tokens the author agent really used, at list price x MODEL_PRICE_MULT)
    +  compute (the time the run held the machine x the hardware's rate),
both measured, so a longer run costs proportionally more and a shorter one less (`actual`). Runs have no time limit.
Before a run starts its estimate is put on hold. While it runs, the hold is topped up from the balance whenever what
the run has used comes close to it (`Ledger.top_up`); when the balance cannot cover it, the run is stopped and can be
continued after credits are added. When it ends the hold is released and the measured usage is charged, past the
estimate too (`Ledger.settle`), whether the run finishes, fails or is stopped.

Two kinds of credits, kept apart in the ledger's `pool` column:
    free   the welcome allowance and the owner's grants. They pay for basic CPU studies only.
    paid   credits that were bought (or granted as paid by the owner). They pay for anything.
A CPU study spends free credits first and paid credits after.

Plans (`PLANS`): Basic is every account: the free allowance, and credits to buy. Pro is a monthly Stripe subscription
that adds paid credits each month. GPU studies are for paying accounts (`entitlement`: Pro, or bought credits) with a
connected GPU host (rhweb/compute.py, rhweb/gpu.py), and are held against paid credits alone, so the free allowance can
never rent a GPU (`study_class`, `Ledger.hold`, `Ledger.move_hold`).

Buying credits: `StripeCheckout` (Stripe's hosted Checkout page and a signed webhook) when the Stripe keys
are in the environment, in test mode unless live is switched on. Without keys `TestCheckout` adds credits
instantly, charges no one, and marks the ledger row `purchase_test`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass

from .db import DB, now

log = logging.getLogger("rhweb.billing")

CENTS_PER_CREDIT = 1

# credits per hour of the machine a run occupies. CPU is the platform's own machine; a GPU tier is what the GPU host
# (rhweb/gpu.py, Modal) charges for it, list price read 2026-10-12 incl. ~0.15 USD/h of CPU and memory, times the
# margin (RH_GPU_MARGIN, default 1.4: `set_gpu_margin`). Check the provider's page before changing a price.
GPU_USD_PER_HOUR = {"gpu-t4": 0.59 + 0.15, "gpu-l4": 0.80 + 0.15, "gpu-a100": 2.50 + 0.15, "gpu-h100": 3.95 + 0.15}
GPU_MARGIN = 1.4
COMPUTE_RATES = {
    "cpu":      {"label": "CPU (8 vCPU)", "credits_per_hour": 20},
    "gpu-t4":   {"label": "GPU T4 16 GB", "credits_per_hour": 0},
    "gpu-l4":   {"label": "GPU L4 24 GB", "credits_per_hour": 0},
    "gpu-a100": {"label": "GPU A100 80 GB", "credits_per_hour": 0},
    "gpu-h100": {"label": "GPU H100 80 GB", "credits_per_hour": 0},
}


def set_gpu_margin(margin: float) -> None:
    """GPU tiers' credits per hour = the provider's cost x `margin` (never below cost), rounded up to a whole credit."""
    global GPU_MARGIN
    GPU_MARGIN = max(1.0, float(margin))
    for k, usd in GPU_USD_PER_HOUR.items():
        COMPUTE_RATES[k]["credits_per_hour"] = math.ceil(round(usd * 100 * GPU_MARGIN / CENTS_PER_CREDIT, 6))   # (round: no float noise)


set_gpu_margin(GPU_MARGIN)


def gpu_credits(hardware: str, seconds: float) -> int:
    """What `seconds` of a GPU tier cost, rounded up to a whole credit (0 for no time)."""
    rate = COMPUTE_RATES[hardware_key(hardware)]["credits_per_hour"]
    return math.ceil(rate * max(0.0, float(seconds or 0)) / 3600) if seconds and seconds > 0 else 0


DEFAULT_GPU = "gpu-t4"      # a brief that says "gpu" without a tier is priced as the entry tier
_GPU_WORD = re.compile(r"(?<![a-z])(gpus?|cuda|nvidia|tesla|[rg]tx|t4|l4|l40s?|v100|a10g?|a100|h100|a[456]000)(?![a-z])|(?<!\d)[2345]0[6789]0(?!\d)")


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


# Model usage: the run's tokens priced with the list prices in rhweb/agent/fallback.py (PRICES), in US dollars, then
# turned into credits at 100 per dollar times MODEL_PRICE_MULT (RH_MODEL_PRICE_MULT; the app sets it from the settings).
MODEL_PRICE_MULT = 0.33       # the owner's choice (Oct 15 2026): a third of list price
# What the author agent's tokens come to per minute of work, at list price: measured on finished studies (Oct 2026: about
# $5.4-6.0 for 60-73 minutes). Used for the estimate, and for a run whose tokens were not reported (an older executor).
AGENT_USD_PER_MINUTE = 0.10

PACKS = [
    {"id": "starter", "usd": 10, "credits": 1000, "note": "about 5 quick studies"},
    {"id": "lab", "usd": 50, "credits": 5500, "note": "10% bonus"},
    {"id": "group", "usd": 200, "credits": 24000, "note": "20% bonus"},
]


# What an account can be on. `buy` says whether anything can be bought for it today.
PLANS = [
    {"id": "basic", "name": "Basic", "buy": True, "status": "open", "price": "$0", "per": "pay as you go",
     "what": "CPU studies. Free welcome credits, and credits when you want to run more. Bought credits also run GPU studies.",
     "features": ["CPU studies", "GPU studies on bought credits", "Pay only for what a run uses"]},
    {"id": "pro", "name": "Pro", "buy": True, "status": "open", "price": "$20", "per": "a month",
     "what": "GPU studies, with 2000 credits added every month and two GPUs at once.",
     "features": ["Everything in Basic", "2000 credits a month", "GPU studies, T4 to H100", "Two GPU jobs at once"]},
]
PRO_ACTIVE = ("active", "trialing", "past_due")     # a subscription in these states keeps the Pro plan (past_due: Stripe is still retrying)


def plan_of(db: DB, user_id: int) -> str:
    """The account's plan: `pro` while its row says so (set and cleared by the Stripe subscription's webhooks), else `basic`."""
    row = db.one("SELECT plan FROM users WHERE id=?", (user_id,))
    return "pro" if row and row["plan"] == "pro" else "basic"


GPU_PAID_KINDS = ("purchase", "grant_paid", "subscription")     # money that really came in (not a no-card test top-up)


def entitlement(db: DB, user_id: int) -> str:
    """What may run GPU studies: `pro` (the plan), `paid` (the account has bought credits or was granted paid ones),
    or `basic` (free credits only: CPU studies). Decided here, on the server, at every start (compute.check)."""
    if plan_of(db, user_id) == "pro":
        return "pro"
    row = db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND delta > 0 AND kind IN (?,?,?) LIMIT 1", (user_id, *GPU_PAID_KINDS))
    return "paid" if row else "basic"


MAX_RUN_USD = 100_000.0     # a model-usage figure above this (or not a finite number) is not believed


def usable_usd(usd) -> bool:
    """A model-usage figure that can be charged: a finite number from 0 to MAX_RUN_USD."""
    try:
        return math.isfinite(float(usd)) and 0 <= float(usd) <= MAX_RUN_USD
    except (TypeError, ValueError):
        return False


def model_credits(usd: float, mult: float | None = None) -> int:
    """Credits for model usage worth `usd` at list price (0 for a figure that is not usable)."""
    mult = MODEL_PRICE_MULT if mult is None else float(mult)
    if not usable_usd(usd or 0) or not math.isfinite(mult):
        return 0
    return max(0, round(float(usd or 0) * 100 * max(0.0, mult)))


def estimate(profile: str = "quick", hardware: str = "cpu", minutes: float = 30, mult: float | None = None) -> dict:
    """The expected cost of a run of `minutes`: the agent's usual token use and the machine time, both for that long.
    It is what is held at the start; the charge is what the run really uses (`actual`)."""
    hardware = hardware_key(hardware)
    rate = COMPUTE_RATES[hardware]["credits_per_hour"]
    minutes = max(1.0, float(minutes or 30))
    compute = max(1, round(rate * minutes / 60))
    fee = max(1, model_credits(AGENT_USD_PER_MINUTE * minutes, mult))
    return {"profile": profile, "hardware": hardware, "hardware_label": COMPUTE_RATES[hardware]["label"],
            "study_class": study_class(hardware), "minutes": minutes, "research_fee": fee, "compute": compute,
            "total": fee + compute, "usd": round((fee + compute) * CENTS_PER_CREDIT / 100, 2)}


def actual(hardware: str, seconds: float, model_usd: float | None = None, agent_seconds: float = 0.0,
           mult: float | None = None) -> int:
    """What a run costs, in proportion to what it used: compute for the `seconds` it held the machine, plus the model
    usage the agent really had (`model_usd`, its tokens at list price), whether the run finished, failed or was
    stopped. Tokens are spent either way, so stopping a run just before it ends is not a way to have the work for the
    price of the machine time; a run stopped before the agent did anything pays for nothing but its seconds. When the
    tokens were not reported (`model_usd` None: an older executor), the agent's minutes stand in for them at the
    measured rate (AGENT_USD_PER_MINUTE)."""
    rate = COMPUTE_RATES[hardware_key(hardware)]["credits_per_hour"]
    seconds = max(0.0, float(seconds or 0))
    compute = max(1, round(rate * seconds / 3600)) if seconds > 0 else 0
    if model_usd is None or not usable_usd(model_usd):     # not reported, or not believable: the agent's minutes
        model_usd = AGENT_USD_PER_MINUTE * max(0.0, float(agent_seconds or 0)) / 60
    return compute + model_credits(model_usd, mult)


class InsufficientCredits(Exception):
    """`balance` is what could have paid for the run: paid credits alone when `paid_only` (a GPU study)."""

    def __init__(self, balance: int, needed: int, paid_only: bool = False):
        super().__init__(f"balance {balance} < needed {needed}" + (" (paid credits only)" if paid_only else ""))
        self.balance, self.needed, self.paid_only = balance, needed, paid_only

    def message(self, what: str = "This run") -> str:
        """The sentence the person reads."""
        if self.paid_only:
            return (f"{what} is a GPU study, and GPU time is paid for with purchased credits: it needs {self.needed} "
                    f"and you have {self.balance} purchased. Your free credits cover CPU studies only.")
        return f"{what} needs {self.needed} credits and you have {self.balance}. Add credits to start it."


HOLD_NOTE = "We'll place a hold on your credits and return any that go unused."
USAGE_NOTE = ("You pay for what the study really uses: its compute time and the model's work. If it needs more than the "
              "estimate, the rest comes from your balance; if your credits run out it stops, and it continues from there "
              "when you add credits and run it again.")
OUT_OF_CREDITS = ("Your credits ran out while the study was running, so it was stopped. Its work is kept: add credits and "
                  "run it again, and it continues from where it stopped.")


class NotConfirmed(Exception):
    """A run was asked for without its owner confirming its estimate as it stands: nothing is held."""

    def __init__(self, credits: int):
        self.credits = int(credits)
        super().__init__(f"The estimated cost is {self.credits} credits. {HOLD_NOTE} Confirm it to start.")


def confirm(estimate, confirmed) -> None:
    """The owner was shown `estimate` and agreed to it: `confirmed` is the number of credits they confirmed. Raises
    NotConfirmed when it is missing or is not the estimate (it changed since they saw it)."""
    want = int(estimate or 0)
    try:
        got = int(confirmed) if confirmed is not None and not isinstance(confirmed, bool) else None
    except (TypeError, ValueError):
        got = None
    if got != want:
        raise NotConfirmed(want)


FREE, PAID = "free", "paid"
OWNER_GRANT_NOTE = "manual grant by Mihir"      # the note of a grant the owner makes by hand or through the settings
WELCOME = "welcome credits"     # the note of the welcome grant's ledger row: how it is told from the owner's grants
PAID_KINDS = ("purchase", "purchase_test", "grant_paid", "subscription")
# the pool of a ledger row; rows written before the column existed have none and are read by their kind
_POOL = "COALESCE(pool, CASE WHEN kind IN ('purchase','purchase_test','grant_paid','subscription') THEN 'paid' ELSE 'free' END)"
_INSERT = "INSERT INTO ledger(user_id, ts, delta, kind, project_id, note, pool) VALUES (?,?,?,?,?,?,?)"
_WELCOMED = "SELECT 1 AS x FROM ledger WHERE user_id=? AND kind='grant' AND (note=? OR (delta > 0 AND ref IS NULL AND lower(note) LIKE ?))"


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

    def record(self, user_id: int, delta: int, kind: str, ref: str, note: str = "") -> bool:
        """A paid-pool row for something the payment processor reported (a purchase, a refund, a dispute).
        `ref` names that one thing and is unique in the ledger: reported twice, it is counted once.
        True when this call wrote the row."""
        return self.db.changed("INSERT OR IGNORE INTO ledger(user_id, ts, delta, kind, project_id, note, pool, ref) VALUES (?,?,?,?,?,?,?,?)",
                               (user_id, now(), int(delta), kind, None, note, PAID, ref)) == 1

    def purchase(self, user_id: int, credits: int, ref: str, note: str = "") -> bool:
        return self.record(user_id, credits, "purchase", ref, note)

    def apply_pending_grants(self, spec: str) -> list[tuple[str, int]]:
        """Grants the owner wrote into the server's settings (RH_PENDING_GRANTS), for a host whose database he
        cannot reach with `rhweb grant`: "login=credits" pairs, comma separated, "!paid" after the number for
        paid credits. Each pair is applied once, ever (its ledger row has a unique reference), at server start;
        a login with no account yet gets one, and the grant waits there for the first sign-in, on top of the
        welcome credits. The row's note is OWNER_GRANT_NOTE, and a pair is skipped when the account already has
        a grant of that amount whose note begins with it: a grant written by hand under the same note is the
        same grant, not a second one. Returns the pairs applied by this call. A pair that cannot be read is
        skipped and logged."""
        done = []
        for part in [x.strip() for x in str(spec or "").split(",") if x.strip()]:
            m = re.fullmatch(r"([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)\s*=\s*([0-9]{1,6})(!paid)?", part)
            if not m or not int(m.group(2)):
                log.warning("pending grant not understood, skipped: %r", part[:80])
                continue
            login, credits, paid = m.group(1), int(m.group(2)), bool(m.group(3))
            find = "SELECT id FROM users WHERE login=? COLLATE NOCASE ORDER BY (login=?) DESC, id LIMIT 1"
            u = self.db.one(find, (login, login))
            if not u:
                self.db.run("INSERT OR IGNORE INTO users(login, name, auth, created) VALUES (?,?,?,?)", (login, login, "github", now()))
                u = self.db.one(find, (login, login))
            ref = f"owner-grant:{login.lower()}:{credits}" + (":paid" if paid else "")
            if self.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND delta=? AND kind=? AND lower(note) LIKE ?",
                           (u["id"], credits, "grant_paid" if paid else "grant", OWNER_GRANT_NOTE.lower() + "%")):
                log.warning("pending grant skipped, already made under the note %r: %s +%d", OWNER_GRANT_NOTE, login, credits)
                continue
            if self.db.changed("INSERT OR IGNORE INTO ledger(user_id, ts, delta, kind, project_id, note, pool, ref) VALUES (?,?,?,?,?,?,?,?)",
                               (u["id"], now(), credits, "grant_paid" if paid else "grant", None, OWNER_GRANT_NOTE,
                                PAID if paid else FREE, ref)) == 1:
                log.warning("pending grant applied: %s +%d %s credits", login, credits, "paid" if paid else "free")
                done.append((login, credits))
        return done

    def grant_signup(self, user_id: int, credits: int) -> bool:
        """The welcome credits, once per account; True when this call gave them. A grant the owner made before the
        person's first sign-in (`rhweb grant` for a login that has no account yet, or a pair in RH_PENDING_GRANTS) does
        not stand in for them: it comes on top. One thing does stand in for them: free credits the owner wrote into the
        ledger by hand under OWNER_GRANT_NOTE (a row with no `ref`; the settings' grants have one) for an account that
        was there already and could not run anything yet. Those were its credits, and letting it in later does not
        give them a second time. Checked and written in one transaction, and the row's unique ref ("welcome:<id>")
        holds even against a second process: two sign-ins (or two redeemed QR codes) at once give them once."""
        if credits <= 0:
            return False
        with self.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                done = c.execute(_WELCOMED, (user_id, WELCOME, OWNER_GRANT_NOTE.lower() + "%")).fetchone()
                wrote = 0
                if not done:
                    wrote = c.execute("INSERT OR IGNORE INTO ledger(user_id, ts, delta, kind, project_id, note, pool, ref) VALUES (?,?,?,?,?,?,?,?)",
                                      (user_id, now(), int(credits), "grant", None, WELCOME, FREE, f"welcome:{user_id}")).rowcount
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return wrote == 1

    def welcomed(self, user_id: int) -> bool:
        """Whether the account has had its welcome credits (or the owner's hand grant that stands in for them)."""
        return self.db.one(_WELCOMED, (user_id, WELCOME, OWNER_GRANT_NOTE.lower() + "%")) is not None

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

    def move_hold(self, user_id: int, src: str, dst: str, credits: int) -> int:
        """Hold `credits` of paid credits under `dst` (a GPU job), taken first from what `src` (its study) holds in the
        paid pool, then from the paid balance: a study's confirmed hold pays for its GPU jobs without being held twice.
        Raises InsufficientCredits and moves nothing when the two together are short. -> credits moved from `src`."""
        credits = max(1, int(credits))
        with self.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                row = c.execute(f"SELECT COALESCE(SUM(delta), 0) AS h FROM ledger WHERE project_id=? AND kind IN ('hold','release') "
                                f"AND {_POOL}='paid'", (src,)).fetchone()
                from_src = min(credits, max(0, -int(row["h"])))
                bal = self._balances(c, user_id)
                if from_src + max(0, bal["paid"]) < credits:
                    raise InsufficientCredits(from_src + max(0, bal["paid"]), credits, True)
                if from_src:
                    c.execute(_INSERT, (user_id, now(), from_src, "release", src, f"moved to {dst}", PAID))
                c.execute(_INSERT, (user_id, now(), -credits, "hold", dst, "GPU job held: it runs at most as long as this buys", PAID))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return from_src

    def held(self, project_id: str) -> int:
        """Credits this project holds right now (0 when it holds none)."""
        row = self.db.one("SELECT COALESCE(SUM(delta), 0) AS h FROM ledger WHERE project_id=? AND kind IN ('hold','release')",
                          (project_id,))
        return max(0, -int(row["h"] if row else 0))

    def top_up(self, user_id: int, project_id: str, credits: int, paid_only: bool = False) -> int:
        """Hold up to `credits` more for a run in progress that has come close to what it holds: free credits first,
        then paid ones (`paid_only`: paid alone). Holds what the balance allows when it is less. -> credits added."""
        credits = max(0, int(credits))
        if not credits:
            return 0
        with self.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                bal = self._balances(c, user_id)
                take = min(credits, max(0, bal["paid"] if paid_only else bal["total"]))
                from_free = 0 if paid_only else min(max(0, bal["free"]), take)
                note = "more held: the run has used close to what was held"
                if from_free:
                    c.execute(_INSERT, (user_id, now(), -from_free, "hold", project_id, note, FREE))
                if take - from_free:
                    c.execute(_INSERT, (user_id, now(), -(take - from_free), "hold", project_id, note, PAID))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return take

    def settle(self, user_id: int, project_id: str, used: int, paid_only: bool = False) -> int:
        """Release this project's outstanding hold and charge what was used, all of it: past the hold, the rest comes
        from the balance (free credits first, unless `paid_only`), and never more than the hold and the balance hold
        together, so a balance does not go below zero. Settling a project that holds nothing charges nothing."""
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
                bal = self._balances(c, user_id)
                free_av = held.get(FREE, 0) + (0 if paid_only else max(0, bal["free"]))
                paid_av = held.get(PAID, 0) + max(0, bal["paid"])
                want = max(0, int(used))
                charge = min(want, free_av + paid_av)
                if charge < want:
                    log.warning("project %s used %d credits; the hold and the balance covered %d", project_id, want, charge)
                from_free = min(charge, free_av)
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
    """The processor could not be reached or refused; or a webhook that is not what it claims to be. `card`: the bank
    declined the card, and the message is the one meant for the cardholder."""

    def __init__(self, message: str = "", card: bool = False):
        super().__init__(message)
        self.card = card


STRIPE_SESSIONS = "https://api.stripe.com/v1/checkout/sessions"
STRIPE_TOLERANCE_S = 300        # a signed event older than this is refused (a recorded one played again)
STRIPE_MIN_CENTS = 50           # the smallest card payment Stripe takes in US dollars
STUDY = "study"                 # what a payment for one study's cost is called where a pack has its name
STUDY_MAX = 100_000             # credits: no single study's payment is larger than this ($1,000)


def study_payment(cost) -> dict | None:
    """What paying for one study by card comes to. One credit is one cent, so the payment is the study's cost,
    and never under the card minimum: a study cheaper than that is paid for with the minimum, and the credits
    it does not use stay in the account (`extra`). None for a cost no payment is made for."""
    cost = int(cost or 0)
    if cost <= 0 or cost > STUDY_MAX:
        return None
    cents = max(STRIPE_MIN_CENTS, cost * CENTS_PER_CREDIT)
    return {"id": STUDY, "credits": cents // CENTS_PER_CREDIT, "cents": cents, "usd": f"{cents / 100:.2f}",
            "cost": cost, "extra": cents // CENTS_PER_CREDIT - cost}


CREDITS = "credits"             # any amount of credits, chosen in the "Add credits" window: one credit per cent
CREDITS_MIN_CENTS = 500         # the smallest amount that window sells ($5)
CREDITS_MAX_CENTS = 100_000     # and the largest ($1,000)
PRESETS_CENTS = (500, 1000, 2500, 5000)
# kept out of the in-page form: money that takes days to arrive, or a page of its own to pay on. Cards stay; the page
# also hides Stripe's Link (it offers bank payments), which the intent still allows. The page's form excludes the same list (static/credits.js).
EXCLUDED_METHODS = ("us_bank_account", "cashapp", "klarna", "amazon_pay", "affirm", "afterpay_clearpay")


def credits_payment(cents) -> dict | None:
    """An amount of credits bought in the "Add credits" window, in cents: CREDITS_MIN_CENTS to CREDITS_MAX_CENTS."""
    try:
        cents = int(cents)
    except (TypeError, ValueError):
        return None
    if not CREDITS_MIN_CENTS <= cents <= CREDITS_MAX_CENTS:
        return None
    return _item(CREDITS, cents // CENTS_PER_CREDIT)


def _item(pack_id, credits=None) -> dict | None:
    """What is sold under this name: a pack, a study's cost or an amount of credits (`credits`, as many cents).
    None when it is none of them."""
    pack = next((p for p in PACKS if p["id"] == pack_id), None)
    if pack:
        return {"id": pack["id"], "credits": pack["credits"], "cents": pack["usd"] * 100, "usd": str(pack["usd"]),
                "name": f"{pack['credits']} compute credits ({pack['id']} pack)", "what": f"{pack['id']} pack"}
    if pack_id == STUDY and re.fullmatch(r"[0-9]{1,7}", str(credits or "")) and STRIPE_MIN_CENTS <= int(credits) * CENTS_PER_CREDIT and int(credits) <= STUDY_MAX:
        n = int(credits)
        return {"id": STUDY, "credits": n, "cents": n * CENTS_PER_CREDIT, "usd": f"{n * CENTS_PER_CREDIT / 100:.2f}",
                "name": f"{n} compute credits (one study)", "what": "study payment"}
    if pack_id == CREDITS and re.fullmatch(r"[0-9]{1,7}", str(credits or "")) and CREDITS_MIN_CENTS <= int(credits) * CENTS_PER_CREDIT <= CREDITS_MAX_CENTS:
        n = int(credits)
        return {"id": CREDITS, "credits": n, "cents": n * CENTS_PER_CREDIT, "usd": f"{n * CENTS_PER_CREDIT / 100:.2f}",
                "name": f"{n} compute credits", "what": "credit purchase"}
    return None


def _what(row: dict) -> str:
    """A payment's row in words: "the lab pack", "the study payment"."""
    return {STUDY: "the study payment", CREDITS: "the credit purchase", "pro": "the Pro month"}.get(row["pack"]) or f"the {row['pack']} pack"


def _meta(obj: dict) -> dict:
    """An event object's metadata, whatever shape it came in."""
    return obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}


PARK_DAYS = 90                  # how long a refund or dispute for a payment that never becomes known is kept
_UNFULFILLED = object()         # what the paid step answers for money it could not match to a pack
# the events the webhook endpoint must be subscribed to (docs/BILLING.md)
STRIPE_EVENTS = ("payment_intent.succeeded", "checkout.session.completed", "checkout.session.async_payment_succeeded", "checkout.session.async_payment_failed",
                 "checkout.session.expired", "charge.succeeded", "charge.refunded", "charge.dispute.created", "charge.dispute.closed")


class StripeCheckout:
    """Credit packs bought on Stripe's hosted Checkout page (docs/BILLING.md has the owner's set-up steps).

    The card is typed on Stripe's page: no card data reaches this server. `start` asks Stripe for a Checkout
    Session and returns its address; it gives no credits. Credits are written only by `fulfil`, from an event
    whose signature `verify` has checked with the webhook secret, once per session (the ledger's unique `ref`),
    and only when the amount Stripe says was paid is the pack's price. Keys come from the environment
    (RH_STRIPE_SECRET_KEY, RH_STRIPE_WEBHOOK_SECRET). A live key does nothing unless RH_STRIPE_LIVE=1: test
    mode is the default. Nothing here stores a key or a card."""

    def __init__(self, ledger: "Ledger", secret_key: str = "", webhook_secret: str = "", allow_live: bool = False, post=None, tax: bool = False,
                 publishable_key: str = "", http=None):
        self.ledger, self.secret_key, self.webhook_secret, self.allow_live = ledger, secret_key or "", webhook_secret or "", allow_live
        self._post, self.tax = post, tax
        self.publishable_key, self._http = publishable_key or "", http
        self._synced: dict[str, float] = {}
        self.pro_cents, self.pro_credits = 2000, 2000      # the Pro plan's monthly price and credits (the app sets them from the settings)

    @property
    def inpage(self) -> bool:
        """The card form inside the site's own pages (Stripe's Payment Element): needs the publishable key of the
        same mode as the secret key."""
        return self.ready and self.publishable_key.startswith("pk_live_" if self.live else "pk_test_")

    # ---- the in-page payment: a PaymentIntent, on a Stripe customer per account that keeps its saved cards
    def _api(self, method: str, path: str, form: dict | None = None, idem: str | None = None) -> dict:
        """One call to Stripe. Raises PaymentError in words a person can read (never the key; Stripe's own text only
        for a card the bank declined, which is meant for the cardholder)."""
        url = "https://api.stripe.com/v1/" + path
        try:
            if self._http is not None:
                status, body = self._http(method, url, form or {}, self.secret_key)
            else:
                import requests
                r = requests.request(method, url, data=form if method != "GET" else None, params=form if method == "GET" else None,
                                     auth=(self.secret_key, ""), timeout=20, headers={"Idempotency-Key": idem} if idem else None)
                status, body = r.status_code, r.json()
        except Exception as e:
            raise PaymentError(f"The card service could not be reached ({type(e).__name__}).") from None
        if status != 200 or not isinstance(body, dict):
            err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
            log.error("stripe: %s %s answered %s (%s %s %s)", method, path.split("?")[0][:60], status, str(err.get("type"))[:60],
                      str(err.get("code"))[:60], str(err.get("param"))[:60])
            if err.get("type") == "card_error":
                raise PaymentError(str(err.get("message") or "The card was declined.")[:200], card=True)
            raise PaymentError("The card service refused the request.")
        return body

    def customer(self, user_id: int, create: bool = False) -> str | None:
        """The Stripe customer that keeps this account's saved cards (one per mode). Made at the first purchase."""
        db = self.ledger.db
        row = db.one("SELECT customer FROM stripe_customers WHERE user_id=? AND livemode=?", (user_id, int(self.live)))
        if row or not create:
            return row["customer"] if row else None
        c = self._api("POST", "customers", {"description": f"Stemma account {user_id}", "metadata[user_id]": str(user_id)},
                      idem=uuid.uuid4().hex)       # two at once make two customers; the first one written is kept
        if not str(c.get("id", "")).startswith("cus_"):
            raise PaymentError("The card service refused the request.")
        db.run("INSERT OR IGNORE INTO stripe_customers(user_id, livemode, customer, created) VALUES (?,?,?,?)", (user_id, int(self.live), c["id"], now()))
        return self.customer(user_id)

    def cards(self, user_id: int) -> list[dict]:
        """The account's saved cards: id, brand, last four digits, expiry. Nothing else about a card is read."""
        cus = self.customer(user_id)
        if not cus:
            return []
        body = self._api("GET", f"customers/{cus}/payment_methods", {"type": "card", "limit": "10"})
        out, seen = [], set()
        for pm in body.get("data") or []:
            card = pm.get("card") if isinstance(pm, dict) and isinstance(pm.get("card"), dict) else None
            same = (card or {}).get("fingerprint") or (card or {}).get("last4"), (card or {}).get("exp_month"), (card or {}).get("exp_year")
            if card and same in seen:               # the same card saved again by a later purchase: listed once
                continue
            seen.add(same)
            if card and re.fullmatch(r"pm_[A-Za-z0-9]{1,250}", str(pm.get("id", ""))):
                out.append({"id": pm["id"], "brand": str(card.get("brand") or "card")[:20], "last4": str(card.get("last4") or "")[:4],
                            "exp": f"{int(card.get('exp_month') or 0):02d}/{str(card.get('exp_year') or '')[-2:]}"})
        return out

    def pay(self, user_id: int, item: dict, return_url: str, payment_method: str | None = None, project_id: str | None = None) -> dict:
        """A PaymentIntent for `item` (an amount of credits or a study's cost) on the account's Stripe customer, the card
        kept for next time. With `payment_method` (one of the account's saved cards) it is confirmed here; without, the page
        confirms it with the card typed into Stripe's form. Returns {"payment", "client_secret", "status"}. Gives no credits
        itself unless Stripe says at once that the money arrived; otherwise they come with `payment_intent.succeeded`,
        `charge.succeeded` or `sync`, whichever is first, once (the ledger's unique reference)."""
        if not self.inpage:
            raise PaymentError("Card payments are not open yet.")
        pm = None
        if payment_method is not None and not re.fullmatch(r"pm_[A-Za-z0-9]{1,250}", str(payment_method)):
            raise PaymentError("That card is not one of yours.")
        cus = self.customer(user_id, create=True)
        if payment_method:
            pm = self._api("GET", f"payment_methods/{payment_method}")
            if pm.get("customer") != cus:           # only a card this account saved
                raise PaymentError("That card is not one of yours.")
        pay = uuid.uuid4().hex
        form = {"amount": str(item["cents"]), "currency": "usd", "customer": cus, "setup_future_usage": "off_session",
                "automatic_payment_methods[enabled]": "true", "description": item["name"],
                **{f"excluded_payment_method_types[{i}]": t for i, t in enumerate(EXCLUDED_METHODS)},
                "metadata[user_id]": str(user_id), "metadata[pack]": item["id"], "metadata[payment]": pay,
                "metadata[credits]": str(item["credits"])}
        if project_id:
            form["metadata[project]"] = project_id
        if pm:
            form.update({"payment_method": payment_method, "confirm": "true", "return_url": return_url})
        self._payment(pay, user_id, item, project_id=project_id)
        try:
            pi = self._api("POST", "payment_intents", form, idem=pay)
        except PaymentError as e:
            if not e.card:                          # no answer we can read: Stripe may still have taken it (then the webhook credits it)
                raise PaymentError("The card service did not answer in time. If the payment went through, its credits "
                                   "appear in your history in a minute; check there before paying again.") from None
            self._set(pay, status="failed")
            return {"payment": pay, "client_secret": None, "status": "failed", "error": str(e)}
        if not re.fullmatch(r"pi_[A-Za-z0-9]{1,250}", str(pi.get("id", ""))):
            raise PaymentError("The card service refused the request.")
        self._set(pay, payment_intent=pi["id"])
        if pi.get("status") == "succeeded":         # a saved card that went through at once
            self._intent_paid(pi)
        return {"payment": pay, "client_secret": pi.get("client_secret"), "status": pi.get("status")}

    def sync(self, row: dict) -> dict:
        """Ask Stripe how an open in-page payment stands, for a page waiting on it, and credit it if the money has arrived
        before the webhook said so (the same one grant either way). At most every 2 seconds per payment."""
        if row["status"] != "open" or row["session_id"] or not row["payment_intent"] or not self.ready:
            return row
        t = time.time()
        if t - self._synced.get(row["id"], 0) < 2:
            return row
        if len(self._synced) > 1000:                # forget old entries: only the last few seconds matter
            self._synced = {k: v for k, v in self._synced.items() if t - v < 10}
        self._synced[row["id"]] = t
        try:
            pi = self._api("GET", f"payment_intents/{row['payment_intent']}")
        except PaymentError:
            return row
        if pi.get("status") == "succeeded":
            self._intent_paid(pi)
        return self._find(pay=row["id"]) or row

    def _intent(self, obj: dict, kind: str) -> int | None:
        """payment_intent.succeeded: an in-page payment went through."""
        if obj.get("status") != "succeeded":
            return None
        if not (self._find(payment_intent=obj.get("id")) or self._find(pay=_meta(obj).get("payment"))):
            return None
        return self._intent_paid(obj)

    def _intent_paid(self, pi: dict) -> int:
        """The money of an in-page payment arrived: the credits of the payment we opened, once, if Stripe took its exact amount."""
        row = self._find(payment_intent=pi.get("id")) or self._find(pay=_meta(pi).get("payment"))
        if not row or row["session_id"]:
            return 0
        return self._fulfil_intent(row, str(pi.get("id") or ""), pi.get("amount_received", pi.get("amount")), pi.get("currency"))

    def _fulfil_intent(self, row: dict, pi: str, amount, currency) -> int:
        if not re.fullmatch(r"pi_[A-Za-z0-9]{1,250}", pi) or (row["payment_intent"] and row["payment_intent"] != pi):
            return 0
        if amount != row["amount"] or str(currency).lower() != "usd" or not self.ledger.db.one("SELECT 1 AS x FROM users WHERE id=?", (row["user_id"],)):
            log.error("stripe: PAID BUT NOT FULFILLED intent=%s amount=%s currency=%s expected=%s user=%s: settle by hand "
                      "(rhweb grant --paid, or refund)", pi[:80], amount, str(currency)[:8], row["amount"], row["user_id"])
            self.ledger.db.run("UPDATE payments SET status='unfulfilled', updated=? WHERE id=? AND status IN ('open','failed')", (now(), row["id"]))
            return 0
        item = _item(row["pack"], row["credits"]) or {"what": f"{row['pack']} pack", "usd": f"{row['amount'] / 100:.2f}"}
        added = self.ledger.purchase(row["user_id"], row["credits"], ref=self._ref({**row, "payment_intent": pi}),
                                     note=f"{item['what']} (${item['usd']}) by card" + ("" if self.live else ", Stripe test mode"))
        self._set(row["id"], payment_intent=pi)
        self.ledger.db.run("UPDATE payments SET status='paid', updated=? WHERE id=? AND status IN ('open','failed','expired')", (now(), row["id"]))
        late = self._unpark(pi)
        late += self._reconcile(row["id"], "refund", "late", f"refund or dispute of {_what(row)} reported before the payment")
        return (row["credits"] if added else 0) + late

    @staticmethod
    def _ref(row: dict) -> str:
        """The ledger reference of a payment's purchase row: its Checkout Session, or its PaymentIntent for an in-page payment."""
        return f"stripe:{row['session_id']}" if row["session_id"] else f"stripe:pi:{row['payment_intent']}"

    @property
    def live(self) -> bool:
        return not self.secret_key.startswith(("sk_test_", "rk_test_"))

    @property
    def ready(self) -> bool:
        return bool(self.secret_key and self.webhook_secret) and (self.allow_live or not self.live)

    def start(self, user_id: int, pack_id: str, base_url: str) -> str:
        """The address of a Checkout page for this pack. Raises PaymentError; nothing is credited here."""
        item = _item(pack_id) if pack_id != STUDY else None
        if not item:
            raise PaymentError("Unknown credit pack.")
        return self._open(user_id, item, f"{base_url}/credits")

    def start_study(self, user_id: int, project_id: str, cost: int, base_url: str) -> str:
        """The address of a Checkout page for one study's cost (`study_payment`): the same payment as a pack's in
        every other way, and the browser comes back to the study's own page. Raises PaymentError."""
        pay = study_payment(cost)
        item = _item(STUDY, pay["credits"]) if pay else None
        if not item or not re.fullmatch(r"[0-9a-f]{12}", str(project_id or "")):
            raise PaymentError("This study cannot be paid for by card.")
        return self._open(user_id, item, f"{base_url}/p/{project_id}", project_id=project_id)

    def _open(self, user_id: int, item: dict, back: str, project_id: str | None = None) -> str:
        if not self.ready:
            raise PaymentError("Card payments are not connected yet.")
        pay = uuid.uuid4().hex                  # our own name for this payment: on the session, and on the charge Stripe makes for it
        form = {"mode": "payment", "client_reference_id": str(user_id),
                "success_url": f"{back}?paid=1&payment={pay}", "cancel_url": f"{back}?paid=0",
                "line_items[0][quantity]": "1", "line_items[0][price_data][currency]": "usd",
                "line_items[0][price_data][unit_amount]": str(item["cents"]),
                "line_items[0][price_data][product_data][name]": item["name"],
                "metadata[user_id]": str(user_id), "metadata[pack]": item["id"], "metadata[payment]": pay,
                "payment_intent_data[metadata][payment]": pay, "payment_intent_data[metadata][user_id]": str(user_id),
                "payment_intent_data[description]": f"{item['credits']} compute credits",
                "adaptive_pricing[enabled]": "false"}       # the price stays in US dollars: the webhook checks the amount against the pack's
        if item["id"] == STUDY:                 # a study's payment has no price list to be checked against: it says its own size
            form["metadata[credits]"] = str(item["credits"])
            form["metadata[project]"] = str(project_id or "")
        if self.tax:                            # Stripe Tax works out and collects sales tax on top of the pack's price
            form["automatic_tax[enabled]"] = "true"
        try:
            if self._post is not None:
                status, body = self._post(STRIPE_SESSIONS, form, self.secret_key)
            else:
                import requests
                r = requests.post(STRIPE_SESSIONS, data=form, auth=(self.secret_key, ""), timeout=20,
                                  headers={"Idempotency-Key": pay})
                status, body = r.status_code, r.json()
        except Exception as e:                  # never the key, never the processor's own text, in what a person reads
            raise PaymentError(f"The payment page could not be reached ({type(e).__name__}).") from None
        url = str((body or {}).get("url") or "") if status == 200 and isinstance(body, dict) else ""
        if not url.startswith("https://checkout.stripe.com/"):
            err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
            log.error("stripe: no checkout page (status %s, %s %s %s)", status, str(err.get("type"))[:60], str(err.get("code"))[:60], str(err.get("param"))[:60])
            raise PaymentError("The payment page could not be opened.")
        self._payment(pay, user_id, item, session_id=str(body.get("id") or "") or None, project_id=project_id)
        return url

    # ---- the payments table: one row per Checkout Session we opened (what was bought, by whom, how it ended)
    def _payment(self, pay: str, user_id: int, item: dict, session_id: str | None = None, project_id: str | None = None) -> None:
        self.ledger.db.run("INSERT OR IGNORE INTO payments(id, user_id, pack, credits, amount, session_id, status, livemode, created, updated, project_id) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (pay, user_id, item["id"], item["credits"], item["cents"], session_id, "open", int(self.live), now(), now(), project_id))

    def _find(self, pay=None, session_id=None, payment_intent=None) -> dict | None:
        db = self.ledger.db
        for col, val in (("id", pay), ("session_id", session_id), ("payment_intent", payment_intent)):
            if val and isinstance(val, str):
                row = db.one(f"SELECT * FROM payments WHERE {col}=?", (val,))
                if row:
                    return row
        return None

    def _set(self, pay: str, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.ledger.db.run(f"UPDATE payments SET {sets}, updated=? WHERE id=?", (*fields.values(), now(), pay))

    def payments(self, user_id: int, limit: int = 20) -> list[dict]:
        """An account's card payments that got as far as being paid, newest first, for its credits page."""
        return self.ledger.db.all("SELECT id, pack, credits, amount, status, refunded, receipt_url, created, project_id FROM payments "
                                  "WHERE user_id=? AND status NOT IN ('open','expired') ORDER BY created DESC LIMIT ?", (user_id, limit))

    def payment_of(self, user_id: int, pay: str) -> dict | None:
        row = self._find(pay=pay) if re.fullmatch(r"[0-9a-f]{32}", str(pay or "")) else None
        return row if row and row["user_id"] == user_id else None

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
        if not any(hmac.compare_digest(want.encode(), g.encode("utf-8", "replace")) for g in given):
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

    def handle(self, event: dict) -> dict:
        """What a verified event changes: {"handled": what it was, "credits": the change in credits}.
        Each event id is acted on once, and each thing it reports (a payment, a refund, a dispute) is one
        ledger row with a unique reference, so a repeat, a retry or two deliveries at once change nothing more."""
        db, eid, kind = self.ledger.db, str(event.get("id") or ""), str(event.get("type") or "")
        obj = (event.get("data") or {}).get("object")
        if not eid or not isinstance(obj, dict) or bool(event.get("livemode")) != self.live:
            return {"handled": "ignored", "credits": 0}
        if db.one("SELECT 1 AS x FROM stripe_events WHERE id=?", (eid,)):
            return {"handled": "duplicate", "credits": 0}
        step = {"payment_intent.succeeded": self._intent, "checkout.session.completed": self._paid, "checkout.session.async_payment_succeeded": self._paid,
                "checkout.session.async_payment_failed": self._not_paid, "checkout.session.expired": self._not_paid,
                "charge.succeeded": self._charge, "charge.refunded": self._refunded,
                "charge.dispute.created": self._disputed, "charge.dispute.closed": self._dispute_closed,
                "invoice.paid": self._invoice_paid, "customer.subscription.created": self._sub_changed,
                "customer.subscription.updated": self._sub_changed, "customer.subscription.deleted": self._sub_changed}.get(kind)
        if step:
            # when Stripe made the event (its own clock; ours if it does not say), kept on the object for a later replay
            obj["_at"] = event["created"] if isinstance(event.get("created"), int) and not isinstance(event.get("created"), bool) else int(time.time())
        credits = step(obj, kind) if step else None
        if credits is _UNFULFILLED:
            credits, kind = 0, "paid_not_fulfilled"
        # remembered only once it has been acted on: an event whose handling broke off is taken up again when Stripe retries
        db.run("INSERT OR IGNORE INTO stripe_events(id, type, ts) VALUES (?,?,?)", (eid[:255], kind[:80], now()))
        return {"handled": kind if credits is not None else "ignored", "credits": credits or 0}

    # ---- the Pro plan: a monthly Stripe subscription (Checkout mode=subscription, price sent inline: nothing to set up
    # in the dashboard). Its webhooks decide the plan; each paid invoice adds the month's credits once (ref stripe:inv:<id>).
    def subscribe(self, user_id: int, base_url: str) -> str:
        """The address of Stripe's page that starts the Pro plan. Raises PaymentError (also when the account already has it)."""
        if not self.ready:
            raise PaymentError("Card payments are not connected yet.")
        if self.subscription_of(user_id, active=True):
            raise PaymentError("This account is already on the Pro plan.")
        back = f"{base_url}/credits"
        form = {"mode": "subscription", "client_reference_id": str(user_id),
                "success_url": f"{back}?pro=1", "cancel_url": f"{back}?pro=0",
                "line_items[0][quantity]": "1", "line_items[0][price_data][currency]": "usd",
                "line_items[0][price_data][unit_amount]": str(self.pro_cents),
                "line_items[0][price_data][recurring][interval]": "month",
                "line_items[0][price_data][product_data][name]": "Stemma Pro",
                "metadata[user_id]": str(user_id), "metadata[plan]": "pro",
                "subscription_data[metadata][user_id]": str(user_id), "subscription_data[metadata][plan]": "pro"}
        cus = self.customer(user_id, create=True)
        if cus:
            form["customer"] = cus
        body = self._api("POST", "checkout/sessions", form, idem=f"pro:{user_id}:{int(time.time() // 600)}")   # a double click opens one page
        url = str(body.get("url") or "")
        if not url.startswith("https://checkout.stripe.com/"):
            raise PaymentError("The payment page could not be opened.")
        return url

    def subscription_of(self, user_id: int, active: bool = False) -> dict | None:
        """The account's latest subscription in this mode (only one in PRO_ACTIVE states when `active`)."""
        q = "SELECT * FROM subscriptions WHERE user_id=? AND livemode=?" + (" AND status IN ('active','trialing','past_due')" if active else "")
        return self.ledger.db.one(q + " ORDER BY updated DESC LIMIT 1", (user_id, int(self.live)))

    def cancel(self, user_id: int, resume: bool = False) -> dict:
        """Cancel the Pro plan at the end of the paid month (or undo that: `resume`). The plan stays until Stripe says
        the subscription has ended (customer.subscription.deleted); nothing is refunded and credits already added stay."""
        sub = self.subscription_of(user_id, active=True)
        if not sub:
            raise PaymentError("This account has no Pro plan to change.")
        body = self._api("POST", f"subscriptions/{sub['id']}", {"cancel_at_period_end": "false" if resume else "true"})
        self._sub_changed(body, "api")
        return self.subscription_of(user_id) or sub

    def _sub_user(self, obj: dict) -> int:
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        uid = str(meta.get("user_id") or "")
        row = self.ledger.db.one("SELECT user_id FROM subscriptions WHERE id=?", (str(obj.get("id") or ""),))
        if row:
            return int(row["user_id"])
        return int(uid) if uid.isdigit() and self.ledger.db.one("SELECT 1 AS x FROM users WHERE id=?", (int(uid),)) else 0

    def _sub_checkout(self, obj: dict) -> int | None:
        """The Pro page was completed: note the subscription; the plan and the credits come with its own events."""
        sub, meta = str(obj.get("subscription") or ""), _meta(obj)
        uid = str(meta.get("user_id") or "")
        if not sub.startswith("sub_") or not uid.isdigit() or meta.get("plan") != "pro":
            return None
        self._sub_row(sub, int(uid), "incomplete", False, None)
        return 0

    def _sub_row(self, sub: str, user_id: int, status: str, cancel: bool, period_end) -> None:
        db = self.ledger.db
        db.run("INSERT INTO subscriptions(id, user_id, status, cancel_at_period_end, period_end, livemode, created, updated) VALUES (?,?,?,?,?,?,?,?) "
               "ON CONFLICT(id) DO UPDATE SET status=CASE WHEN excluded.status='incomplete' THEN subscriptions.status ELSE excluded.status END, "
               "cancel_at_period_end=excluded.cancel_at_period_end, period_end=COALESCE(excluded.period_end, subscriptions.period_end), updated=excluded.updated",
               (sub, user_id, status, int(bool(cancel)), period_end, int(self.live), now(), now()))
        # the plan follows the account's subscriptions: Pro while any is in PRO_ACTIVE, Basic once none is
        on = db.one("SELECT 1 AS x FROM subscriptions WHERE user_id=? AND livemode=? AND status IN ('active','trialing','past_due')", (user_id, int(self.live)))
        db.run("UPDATE users SET plan=? WHERE id=?", ("pro" if on else "basic", user_id))

    def _sub_changed(self, obj: dict, kind: str) -> int | None:
        """customer.subscription.created / updated / deleted (and our own cancel call): the plan follows Stripe's status."""
        sub = str(obj.get("id") or "")
        if not sub.startswith("sub_"):
            return None
        meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        if meta.get("plan") not in (None, "pro"):
            return None
        uid = self._sub_user(obj)
        if not uid:
            raise PaymentError("subscription for an unknown account")   # 500: Stripe retries, by then the Checkout event may be in
        status = "canceled" if kind == "customer.subscription.deleted" else str(obj.get("status") or "incomplete")
        items = ((obj.get("items") or {}).get("data") or [{}]) if isinstance(obj.get("items"), dict) else [{}]
        end = obj.get("current_period_end") or (items[0] or {}).get("current_period_end")
        self._sub_row(sub, uid, status[:30], bool(obj.get("cancel_at_period_end")), end if isinstance(end, int) else None)
        return 0

    def _invoice_paid(self, obj: dict, kind: str) -> int | None:
        """A Pro invoice was paid: the month's credits (paid pool), once per invoice, when it is our price in USD."""
        inv = str(obj.get("id") or "")
        det = ((obj.get("parent") or {}).get("subscription_details") or obj.get("subscription_details") or {})
        sub = str(obj.get("subscription") or det.get("subscription") or "")
        meta = det.get("metadata") if isinstance(det.get("metadata"), dict) else {}
        if not inv.startswith("in_") or not sub.startswith("sub_") or meta.get("plan") not in (None, "pro"):
            return None
        uid = self._sub_user({"id": sub, "metadata": meta})
        if not uid:
            raise PaymentError("invoice for an unknown account")
        if obj.get("amount_paid") != self.pro_cents or str(obj.get("currency")).lower() != "usd":
            log.error("stripe: PAID BUT NOT FULFILLED invoice=%s amount=%s %s (Pro is %s usd): settle by hand", inv[:40],
                      obj.get("amount_paid"), str(obj.get("currency"))[:5], self.pro_cents)
            return _UNFULFILLED
        if not self.subscription_of(uid, active=True):
            self._sub_row(sub, uid, "active", False, None)
        # the invoice's PaymentIntent, so a refund or dispute of this month takes its credits back like a pack's (_reconcile)
        pays = ((obj.get("payments") or {}).get("data") or [{}]) if isinstance(obj.get("payments"), dict) else [{}]
        pi = str(obj.get("payment_intent") or ((pays[0] or {}).get("payment") or {}).get("payment_intent") or "")
        if not pi.startswith("pi_"):            # API 2025-03-31.basil and later: the invoice's payments are asked for
            try:
                got = self._api("GET", "invoice_payments", {"invoice": inv, "limit": "3"})
                for ip in got.get("data") or []:
                    cand = str(((ip or {}).get("payment") or {}).get("payment_intent") or "")
                    if cand.startswith("pi_"):
                        pi = cand
                        break
            except PaymentError:
                pass
            if not pi.startswith("pi_"):
                log.error("stripe: invoice %s has no PaymentIntent: its credits cannot be taken back by a refund; check it by hand", inv[:40])
        ref = f"stripe:pi:{pi}" if pi.startswith("pi_") else f"stripe:inv:{inv}"
        if pi.startswith("pi_"):
            self.ledger.db.run("INSERT OR IGNORE INTO payments(id, user_id, pack, credits, amount, payment_intent, status, livemode, created, updated) "
                               "VALUES (?,?,?,?,?,?,?,?,?,?)", (f"inv:{inv}"[:64], uid, "pro", self.pro_credits, self.pro_cents, pi, "paid", int(self.live), now(), now()))
        got = self.ledger.record(uid, self.pro_credits, "subscription", ref, "Pro plan: the month's credits")
        if pi.startswith("pi_"):
            self._unpark(pi)                    # a refund or dispute that arrived before this invoice
        return self.pro_credits if got else 0

    def fulfil(self, event: dict) -> int:
        return self.handle(event)["credits"]

    def _paid(self, obj: dict, kind: str) -> int | None:
        """A Checkout Session was paid: the pack's credits, once per session, and only when the session is a paid
        one-off purchase of one of our packs at the pack's price, for the account that opened it."""
        if obj.get("mode") == "subscription":
            return self._sub_checkout(obj)
        meta = _meta(obj)
        pack = _item(meta.get("pack"), meta.get("credits"))       # a pack, or a study's cost
        sid = str(obj.get("id") or "")
        price = obj.get("amount_subtotal", obj.get("amount_total"))           # before tax: tax, when collected, comes on top
        row = self._find(pay=meta.get("payment"), session_id=sid)
        user_id = int(meta["user_id"]) if str(meta.get("user_id") or "").isdigit() else 0
        ours = bool(row) or ("pack" in meta and "user_id" in meta)
        wrong = (obj.get("mode") != "payment" or not pack or not sid.startswith("cs_") or price != pack["cents"]
                 or str(obj.get("currency")).lower() != "usd"
                 or not self.ledger.db.one("SELECT 1 AS x FROM users WHERE id=?", (user_id,))
                 or (row and (row["user_id"] != user_id or row["pack"] != pack["id"] or row["credits"] != pack["credits"])))       # not the payment we opened under that name
        if wrong:
            if ours and obj.get("payment_status") == "paid":
                # money was taken for something we cannot match to a pack (a price changed while the page was open, an
                # account gone, another currency): no credits by guesswork, and a line the owner cannot miss
                log.error("stripe: PAID BUT NOT FULFILLED session=%s pack=%s amount=%s currency=%s user=%s: settle by hand "
                          "(rhweb grant --paid, or refund)", sid[:80], str(meta.get("pack"))[:40], price, str(obj.get("currency"))[:8], user_id)
                if row:
                    self._set(row["id"], status="unfulfilled")
                return _UNFULFILLED
            return None
        if obj.get("payment_status") != "paid":         # a slow payment method: the credits come with async_payment_succeeded
            return 0
        if not row:                                     # the session was opened, our note of it was not written
            pay = meta.get("payment") if re.fullmatch(r"[0-9a-f]{32}", str(meta.get("payment") or "")) else uuid.uuid4().hex
            project = meta.get("project") if re.fullmatch(r"[0-9a-f]{12}", str(meta.get("project") or "")) else None
            self._payment(pay, user_id, pack, session_id=sid, project_id=project)
            row = self._find(pay=pay, session_id=sid)
        added = self.ledger.purchase(user_id, pack["credits"], ref=f"stripe:{sid}",
                                     note=f"{pack['what']} (${pack['usd']}) by card" + ("" if self.live else ", Stripe test mode"))
        pi = obj.get("payment_intent") if isinstance(obj.get("payment_intent"), str) else None
        self._set(row["id"], session_id=sid, payment_intent=pi or row["payment_intent"])
        # only a payment nothing else has been said about becomes `paid`: a refund or dispute noted meanwhile keeps its word
        self.ledger.db.run("UPDATE payments SET status='paid', updated=? WHERE id=? AND status IN ('open','failed','expired')", (now(), row["id"]))
        # a refund or a dispute that was reported before this payment was (Stripe retried the payment's event later)
        # is on the row already: what it should have taken back is taken back now
        late = self._unpark(pi)
        late += self._reconcile(row["id"], "refund", "late", f"refund or dispute of the {pack['what']} reported before the payment")
        return (pack["credits"] if added else 0) + late

    def _not_paid(self, obj: dict, kind: str) -> int | None:
        """The payment failed or the page was left: no credits were given, so none are taken; the row says how it ended."""
        row = self._find(pay=_meta(obj).get("payment"), session_id=obj.get("id"))
        if not row:
            return None
        if row["status"] == "open":
            self._set(row["id"], status="failed" if kind.endswith("failed") else "expired")
        return 0

    # ---- a refund or a dispute that names a payment we cannot find yet (its own events have not been handled: Stripe
    # is retrying them) is kept by the payment's intent id and acted on the moment that payment is known here
    def _park(self, obj: dict, kind: str) -> int | None:
        """Keep the event for later. Returns None when it cannot be kept (it names no payment), else the change in
        credits, which is 0 unless the payment became known in the very moment it was being kept."""
        pi = obj.get("payment_intent")
        if not isinstance(pi, str) or not pi.startswith("pi_"):
            return None
        db, body = self.ledger.db, json.dumps(obj)
        if len(body) > 60_000:
            log.error("stripe: %s for a payment not known here (%s) is too large to keep: look at it in the dashboard", kind, pi[:80])
            return None
        db.run("DELETE FROM stripe_parked WHERE ts < ?", (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - PARK_DAYS * 86400)),))
        db.run("INSERT INTO stripe_parked(payment_intent, kind, obj, ts) VALUES (?,?,?,?)", (pi[:255], kind, body, now()))
        log.warning("stripe: %s for a payment not known here yet (%s): kept until the payment is", kind, pi[:80])
        # the payment's own event may have been handled between our look and this note: then nobody else will read it
        return self._unpark(pi) if self._find(payment_intent=pi) else 0

    def _unpark(self, pi: str | None) -> int:
        """Act on what was kept for this payment, in the order it came. Returns the change in credits. An event is
        taken off the list only after it has been acted on: acting twice changes nothing (`_reconcile`), losing it would."""
        if not pi:
            return 0
        db, change = self.ledger.db, 0
        for r in db.all("SELECT id, kind, obj FROM stripe_parked WHERE payment_intent=? ORDER BY id", (pi,)):
            step = {"charge.refunded": self._refunded, "charge.dispute.created": self._disputed, "charge.dispute.closed": self._dispute_closed}[r["kind"]]
            change += step(json.loads(r["obj"]), r["kind"]) or 0
            db.run("DELETE FROM stripe_parked WHERE id=?", (r["id"],))
        return change

    def _charge(self, obj: dict, kind: str) -> int | None:
        """The card was charged: keep Stripe's receipt page for the person (Stripe also emails it when that is on)."""
        row = self._find(pay=_meta(obj).get("payment"), payment_intent=obj.get("payment_intent"))
        if not row:
            return None
        url = str(obj.get("receipt_url") or "")
        pi = obj.get("payment_intent") if isinstance(obj.get("payment_intent"), str) else None
        known = row["payment_intent"]
        if not row["session_id"] and known and pi != known:
            return None                             # an in-page payment's row names its own intent: not this charge's
        self._set(row["id"], payment_intent=pi or row["payment_intent"],
                  receipt_url=url if re.fullmatch(r"https://([a-z0-9-]+\.)*stripe\.com/[^\s<>\"'`\\]{1,1000}", url) else row["receipt_url"])
        if not row["session_id"] and pi and obj.get("paid") is True and obj.get("status") == "succeeded":
            return self._fulfil_intent(self._find(pay=row["id"]), pi, obj.get("amount"), obj.get("currency"))
        return self._unpark(pi) if pi and pi != known else 0

    def _reconcile(self, pay: str, kind: str, key: str, note: str, refunded: int | None = None, dispute: tuple | None = None) -> int:
        """Bring the credits of one payment in line with what Stripe has said about its money, in one transaction.

        Events only add facts, and everything else follows from the facts, inside the transaction:
          - `refunded` on the payment's row: the share of the pack's credits that refunds have reached (it only grows);
          - a row per dispute (`stripe_disputes`): when Stripe last said it was opened, when it last said it was
            closed, and whether it was lost. `dispute` is (dispute id, "open" | "closed" | "lost", event time).
        A dispute is open when its opening is newer than its closing (or it has no closing); lost stays lost.
        The credits that should be taken back are all of the pack's while any dispute is open or lost, else the
        refunded share. What HAS been taken back is read from the ledger (this payment's adjustment rows), never
        from a counter. The difference is written as one row. So a retry, a repeat, a crash between two writes,
        any order of refunds and disputes, an opening and a closing handled in the same instant: all end at the
        same balance, never more taken than the pack gave, never less than is owed. Nothing moves until the
        pack's credits have been granted (`_paid` calls this again when they are).
        Returns the change in credits (negative: taken back)."""
        insert = "INSERT OR IGNORE INTO ledger(user_id, ts, delta, kind, project_id, note, pool, ref) VALUES (?,?,?,?,?,?,?,?)"
        with self.ledger.db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                row = c.execute("SELECT * FROM payments WHERE id=?", (pay,)).fetchone()
                if dispute:
                    did, what, at = dispute
                    c.execute("INSERT OR IGNORE INTO stripe_disputes(id, pay) VALUES (?,?)", (did, pay))
                    col = "opened_at" if what == "open" else "closed_at"
                    c.execute(f"UPDATE stripe_disputes SET {col}=MAX(COALESCE({col}, 0), ?), lost=MAX(lost, ?) WHERE id=?", (int(at), int(what == "lost"), did))
                d = c.execute("SELECT COALESCE(MAX(lost), 0) AS lost, COALESCE(MAX(opened_at IS NOT NULL AND (closed_at IS NULL OR opened_at > closed_at)), 0) AS open "
                              "FROM stripe_disputes WHERE pay=?", (pay,)).fetchone()
                granted = (c.execute("SELECT 1 FROM ledger WHERE ref=? AND kind IN ('purchase','subscription')", (self._ref(row),)).fetchone()
                           if row["session_id"] or row["payment_intent"] else None)
                level = min(row["credits"], max(int(row["refunded"] or 0), int(refunded or 0)))
                state = row["status"]
                if state in ("disputed", "dispute_lost"):   # what it would be with no dispute; the disputes are looked at next
                    state = "paid" if granted else "open"
                if level >= row["credits"] and state in ("paid", "open"):
                    state = "refunded"
                state = "dispute_lost" if d["lost"] else "disputed" if d["open"] else state
                c.execute("UPDATE payments SET refunded=?, status=?, updated=? WHERE id=?", (level, state, now(), pay))
                change = 0
                if granted:
                    taken = -int(c.execute("SELECT COALESCE(SUM(delta), 0) AS s FROM ledger WHERE ref LIKE ?", (f"stripe:adj:{pay}:%",)).fetchone()["s"])
                    owed = row["credits"] if state in ("disputed", "dispute_lost") else level
                    change = taken - owed
                    if change:
                        for n in range(1, 50):      # the reference names this step; a second step under the same name gets a number
                            ref = f"stripe:adj:{pay}:{key}" + ("" if n == 1 else f":{n}")
                            if c.execute(insert, (row["user_id"], now(), change, kind if change < 0 else "dispute_won", None, note, PAID, ref)).rowcount == 1:
                                break
                        else:
                            raise PaymentError("no free ledger reference for this payment")
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return change

    def _refunded(self, obj: dict, kind: str) -> int | None:
        """Money went back to the card: the same share of the pack's credits is taken back (all of them for a full
        refund). Spent credits are taken back too: the balance may go below zero until it is topped up."""
        row = self._find(pay=_meta(obj).get("payment"), payment_intent=obj.get("payment_intent"))
        if not row:
            return self._park(obj, kind)
        paid, back = obj.get("amount"), obj.get("amount_refunded")
        if not isinstance(paid, int) or not isinstance(back, int) or paid <= 0 or back <= 0:
            return 0
        target = row["credits"] if obj.get("refunded") or back >= paid else (row["credits"] * back) // paid
        return self._reconcile(row["id"], "refund", f"refund:{target}", f"refund of {_what(row)} by card", refunded=target)

    def _disputed(self, obj: dict, kind: str) -> int | None:
        """The cardholder's bank questions or disputes the charge: all of that payment's credits not yet taken back
        are withdrawn while it is open. (News of an opening that is older than a closing already known, which is
        Stripe delivering them the wrong way round, opens nothing: `_reconcile` compares their times.)"""
        row = self._find(payment_intent=obj.get("payment_intent"))
        did = str(obj.get("id") or "")[:80]
        if not did:
            return None
        if not row:
            return self._park(obj, kind)
        return self._reconcile(row["id"], "dispute", f"dispute:{did}", f"card dispute on {_what(row)}: credits withdrawn",
                               dispute=(did, "open", int(obj.get("_at") or 0)))

    def _dispute_closed(self, obj: dict, kind: str) -> int | None:
        """A dispute ended. Lost: the money is gone and the credits stay withdrawn. Any other ending (won, or an
        inquiry closed): the charge stands, so the credits come back, less what refunds have returned to the card."""
        row = self._find(payment_intent=obj.get("payment_intent"))
        did = str(obj.get("id") or "")[:80]
        if not did:
            return None
        if not row:
            return self._park(obj, kind)
        lost = obj.get("status") == "lost"
        return self._reconcile(row["id"], "dispute", f"dispute:{did}:{'lost' if lost else 'closed'}",
                               f"card dispute on {_what(row)} " + ("lost" if lost else "closed in the site's favour: credits returned"),
                               dispute=(did, "lost" if lost else "closed", int(obj.get("_at") or 0)))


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
