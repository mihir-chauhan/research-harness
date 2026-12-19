"""Paywall attacks (the checklist of a shared reel, tried against Stemma's own code). Each probe is an attempt to get
paid access without paying, or to keep it after the money went back; it passes when the server refuses."""
from __future__ import annotations

import json
import re

import pytest

from conftest import sign_in
from test_credits import FakeStripe, FakeStripeAPI, PK, SK, WHSEC, hook, paid_event, shop  # noqa: F401  (fixtures)
from test_open_signup import J, SITE, outbox  # noqa: F401  (fixtures)

from rhweb import billing, github


@pytest.fixture
def open_site(make_client, monkeypatch):
    """The public site with email sign-in on (as tests/test_open_signup.py builds it)."""
    monkeypatch.setattr(github, "oauth_exchange", lambda cid, secret, code, redirect: f"tok-{code}")
    monkeypatch.setattr(github.GitHub, "user", lambda self: {"login": self.token.removeprefix("tok-"), "name": "", "avatar_url": ""})
    c = make_client(github_client_id="id", github_client_secret="secret", public_url=SITE, signup_credits=500, dev_login=False,
                    mail_from="Stemma <hello@stemma.example>", resend_api_key="re_test")
    c.base_url = "https://testserver"
    return c


def email_sign_up(c, outbox, address):
    c.cookies.clear()
    assert c.post("/auth/email/send", json={"email": address}, headers=J).status_code == 200, address
    pin = re.search(r"PIN: (\d{3}) (\d{3})", outbox[-1][2])
    r = c.post("/auth/email/verify", json={"pin": pin.group(1) + pin.group(2)}, headers=J)
    assert r.status_code == 200, r.text
    return c.app_ref.state.db.one("SELECT * FROM users WHERE provider='email' AND ext_id=?", (address.lower(),))


# ---- trials: the free welcome allowance is the "trial"; a second one for the same person is the attack
@pytest.mark.parametrize("first,again", [
    ("ada@example.org", "ada+stemma@example.org"),          # plus-addressing: the same mailbox on almost every provider
    ("ada@gmail.com", "a.d.a@gmail.com"),                   # Gmail ignores dots
    ("ada@gmail.com", "ada@googlemail.com"),                # and googlemail.com is gmail.com
    ("ada@gmail.com", "A.da+x@GoogleMail.com"),
])
def test_trial_one_mailbox_gets_the_welcome_credits_once(open_site, outbox, first, again):
    ledger = open_site.app_ref.state.ledger
    a = email_sign_up(open_site, outbox, first)
    assert ledger.balance(a["id"]) == 500
    b = email_sign_up(open_site, outbox, again)
    assert b["id"] != a["id"]                               # a separate account is fine; a second allowance is not
    assert ledger.balance(b["id"]) == 0


def test_trial_different_people_still_each_get_the_welcome_credits(open_site, outbox):
    ledger = open_site.app_ref.state.ledger
    for addr in ("ada@example.org", "grace@example.org", "ada@example.com", "a.da@example.org", "ada@gmail.com"):
        assert ledger.balance(email_sign_up(open_site, outbox, addr)["id"]) == 500, addr     # dots count outside Gmail


def test_trial_delete_and_sign_up_again_by_email_gives_no_second_welcome(open_site, outbox):
    ledger = open_site.app_ref.state.ledger
    a = email_sign_up(open_site, outbox, "ada@example.org")
    assert open_site.post("/api/account/delete", json={"confirm": a["login"], "papers": {}}, headers=J).status_code == 200
    b = email_sign_up(open_site, outbox, "ada@example.org")
    assert ledger.balance(b["id"]) == 0
    c = email_sign_up(open_site, outbox, "ada+again@example.org")       # nor under an alias of the deleted address
    assert ledger.balance(c["id"]) == 0


# ---- entitlements are the server's: what the browser says is never believed
def test_entitlement_the_pro_plan_cannot_be_set_from_any_request(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    for path in ("/api/credits/checkout", "/api/credits/pay", "/api/projects"):
        c.post(path, json={"plan": "pro", "pack": "pro", "cents": 500})
    assert billing.plan_of(c.app_ref.state.db, uid) == "basic"


@pytest.mark.parametrize("cents", [-500, 0, 1, 499, 100_001, 500.0, "500", True, None, [500]])
def test_entitlement_the_amount_typed_in_the_page_is_checked_on_the_server(shop, cents):
    c = shop()
    r = c.post("/api/credits/pay", json={"cents": cents})
    assert r.status_code == 400


# ---- receipts: only Stripe's signed word adds credits, for the amount and mode it was sold at
def test_receipt_an_event_from_the_other_mode_adds_nothing(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    assert hook(c, {**paid_event(uid), "livemode": True}).json()["credits"] == 0
    assert c.app_ref.state.ledger.balances(uid)["paid"] == 0


def test_receipt_a_session_for_another_accounts_payment_is_not_moved_to_mine(shop):
    c = shop()
    db = c.app_ref.state.db
    uid = db.one("SELECT id FROM users")["id"]
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 200
    pay = db.one("SELECT * FROM payments")
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('mallory', 'M', 'github', '2026-12-18T00:00:00Z')")
    mallory = db.one("SELECT id FROM users WHERE login='mallory'")["id"]
    ev = paid_event(mallory, session=pay["session_id"])     # signed by Stripe but naming another account than the one that opened it
    ev["data"]["object"]["metadata"]["payment"] = pay["id"]
    assert hook(c, ev).json()["credits"] == 0
    assert c.app_ref.state.ledger.balances(mallory)["paid"] == 0 and c.app_ref.state.ledger.balances(uid)["paid"] == 0


def test_receipt_the_webhook_with_no_signature_is_refused_and_logs_no_credits(shop):
    c = shop()
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    r = c.post("/stripe/webhook", content=json.dumps(paid_event(uid)).encode(), headers={"content-type": "application/json"})
    assert r.status_code == 400 and c.app_ref.state.ledger.balances(uid)["paid"] == 0


# ---- refunds and cancellations: money back means access back, and owing blocks new work
def test_refund_then_nothing_new_starts_until_the_account_is_square(shop):
    c = shop()
    ledger = c.app_ref.state.ledger
    uid = c.app_ref.state.db.one("SELECT id FROM users")["id"]
    assert c.post("/api/credits/checkout", json={"pack": "starter"}).status_code == 200
    pay = c.app_ref.state.db.one("SELECT * FROM payments")
    ev = paid_event(uid, session=pay["session_id"], payment_intent="pi_test_1")
    ev["data"]["object"]["metadata"]["payment"] = pay["id"]
    assert hook(c, ev).json()["credits"] == 1000
    ledger.hold(uid, "p1", 1500)
    ledger.settle(uid, "p1", 1500)                          # all spent
    refund = {"id": "evt_ref", "type": "charge.refunded", "livemode": False, "data": {"object": {
        "id": "ch_1", "object": "charge", "payment_intent": "pi_test_1", "amount": 1000, "amount_refunded": 1000, "refunded": True,
        "metadata": {"payment": pay["id"]}}}}
    assert hook(c, refund).json()["credits"] == -1000
    assert ledger.balance(uid) < 0
    with pytest.raises(billing.InsufficientCredits):
        ledger.hold(uid, "p2", 1)
    with pytest.raises(billing.InsufficientCredits):
        ledger.hold(uid, "p3", 1, paid_only=True)


# ---- API access: the paid actions answer the same rules whatever calls them
@pytest.mark.parametrize("path", ["/internal/executor/claim", "/internal/executor/jobs/" + "a" * 32 + "/done",
                                  "/internal/executor/model-status"])
def test_api_the_executors_addresses_do_not_exist_without_its_token(shop, path):
    c = shop()
    r = c.post(path, json={"executor": "x", "ok": True, "result": {"model_usd": 0}}, headers={"authorization": "Bearer guess"})
    assert r.status_code == 404


def test_trial_the_mailbox_of_an_address():
    from rhweb.emailpin import mailbox
    assert mailbox(" Ada+Stemma@Example.org ") == "ada@example.org"
    assert mailbox("a.d.a+1@googlemail.com") == mailbox("ADA@gmail.com") == "ada@gmail.com"
    assert mailbox("a.da@example.org") == "a.da@example.org"            # dots matter outside Gmail
    assert mailbox("+x@example.org") == "+x@example.org"                # nothing left before the "+": kept as it is
    assert mailbox("not an address") == ""


def test_trial_an_account_welcomed_before_claims_were_kept_is_claimed_at_start(open_site, outbox, make_client):
    db, ledger = open_site.app_ref.state.db, open_site.app_ref.state.ledger
    a = email_sign_up(open_site, outbox, "ada@gmail.com")
    db.run("DELETE FROM welcome_claims")                    # as on a database from before this change
    again = make_client(github_client_id="id", github_client_secret="secret", public_url="https://stemma.example", signup_credits=500,
                        dev_login=False, mail_from="Stemma <hello@stemma.example>", resend_api_key="re_test")    # the server starts again
    again.base_url = "https://testserver"
    b = email_sign_up(again, outbox, "a.da+2@gmail.com")
    assert ledger.balance(a["id"]) == 500 and again.app_ref.state.ledger.balance(b["id"]) == 0


def test_trial_a_deleted_google_account_signed_in_again_gets_no_second_welcome(open_site):
    from rhweb import account
    db, ledger, app = open_site.app_ref.state.db, open_site.app_ref.state.ledger, open_site.app_ref
    key = app.state.settings.token_key
    db.run("INSERT INTO users(login, name, auth, created, provider, ext_id) VALUES ('ada--g', 'Ada', 'google', '2026-12-18T00:00:00Z', 'google', 'sub-1')")
    a = db.one("SELECT * FROM users WHERE ext_id='sub-1'")
    assert ledger.grant_signup(a["id"], 500, claim=account.welcome_claim(key, a))
    db.run("DELETE FROM ledger WHERE user_id=?", (a["id"],))
    db.run("DELETE FROM users WHERE id=?", (a["id"],))                 # what deleting the account does to these rows
    db.run("INSERT INTO users(login, name, auth, created, provider, ext_id) VALUES ('ada--g2', 'Ada', 'google', '2026-12-18T00:00:00Z', 'google', 'sub-1')")
    b = db.one("SELECT * FROM users WHERE ext_id='sub-1'")
    assert not ledger.grant_signup(b["id"], 500, claim=account.welcome_claim(key, b)) and ledger.balance(b["id"]) == 0
    db.run("INSERT INTO users(login, name, auth, created, provider, ext_id) VALUES ('bob--g', 'Bob', 'google', '2026-12-18T00:00:00Z', 'google', 'sub-2')")
    c = db.one("SELECT * FROM users WHERE ext_id='sub-2'")
    assert ledger.grant_signup(c["id"], 500, claim=account.welcome_claim(key, c))     # another Google account: its own welcome


def test_trial_an_account_welcomed_by_a_hand_grant_claims_its_mailbox_at_once(open_site, outbox):
    from rhweb import account, billing as b
    db, ledger = open_site.app_ref.state.db, open_site.app_ref.state.ledger
    key = open_site.app_ref.state.settings.token_key
    db.run("INSERT INTO users(login, name, auth, created, provider, ext_id) VALUES ('ada--e', 'Ada', 'email', '2026-12-18T00:00:00Z', 'email', 'ada@example.org')")
    a = db.one("SELECT * FROM users WHERE login='ada--e'")
    ledger.add(a["id"], 500, "grant", note=b.OWNER_GRANT_NOTE)       # the owner's hand grant stands in for the welcome
    assert not ledger.grant_signup(a["id"], 500, claim=account.welcome_claim(key, a))     # nothing more, but the mailbox is claimed
    alias = email_sign_up(open_site, outbox, "ada+2@example.org")
    assert ledger.balance(alias["id"]) == 0
