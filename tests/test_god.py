"""The cross-study learner: it reads only consented swarms, only their structure; a proposal is kept only when the
held-out replay says it is better; nothing is applied until a person approves it."""
import json

from rhweb import god
from rhweb.config import load_settings
from rhweb.db import DB, now


def make(tmp_path):
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "data"), "RH_AGENT": "mock"})
    return s, DB(s.data_dir / "platform.db")


def add_study(db, pid, uid, field, winner, losers=("contrarian", "borrow", "scale")):
    db.run("INSERT INTO projects(id, user_id, seed, field, status, backend, created, updated) VALUES (?,?,?,?,?,?,?,?)",
           (pid, uid, "SECRET IDEA " + pid, field, "done", "mock", now(), now()))
    items = [("meta", "meta", {"metric": "loss", "higher_is_better": False})]
    items.append(("node", "n0", {"id": "n0", "round": 0, "score": 10.0, "kept": True, "change": "SECRET CODE"}))
    for i, b in enumerate((winner,) + tuple(losers), 1):
        items.append(("agent", f"a{i}", {"id": f"a{i}", "bias": {"key": b}, "first_gain_round": 1}))
        items.append(("node", f"n{i}", {"id": f"n{i}", "round": i, "agent": f"a{i}", "kept": b == winner,
                                        "score": 5.0 if b == winner else 11.0, "change": "SECRET CHANGE"}))
    for kind, iid, d in items:
        db.run("INSERT INTO swarm_items(project_id, kind, item_id, data, updated) VALUES (?,?,?,?,?)", (pid, kind, iid, json.dumps(d), now()))


def test_only_consented_studies_are_read_and_never_their_words(tmp_path):
    s, db = make(tmp_path)
    db.run("INSERT INTO users(login, auth, created, research_consent) VALUES ('yes','dev',?,1)", (now(),))
    db.run("INSERT INTO users(login, auth, created) VALUES ('no','dev',?)", (now(),))
    add_study(db, "a" * 12, 1, "robotics", "theory")
    add_study(db, "b" * 12, 2, "robotics", "theory")
    recs = god.studies(db)
    assert [r["pid"] for r in recs] == ["a" * 12]
    assert "SECRET" not in json.dumps(recs) and "SECRET" not in json.dumps(god.aggregate(recs))


def test_a_better_policy_is_kept_for_review_and_applied_only_when_approved(tmp_path, monkeypatch):
    s, db = make(tmp_path)
    for k in range(120):          # in physics the 'theory' lineage always wins; the default order starts with mechanism
        db.run("INSERT INTO users(login, auth, created, research_consent) VALUES (?,'dev',?,1)", (f"u{k}", now()))
        add_study(db, f"{k:012x}", k + 1, "physics", "theory", losers=("mechanism", "borrow", "contrarian"))
    monkeypatch.setattr(god, "K", 1)                     # one starting bias: the default (mechanism) never reaches the best
    made = god.propose(db, s)
    kept = [m for m in made if m.get("kind") == "priors" and m["verdict"] == "kept"]
    assert kept and kept[0]["candidate"] > kept[0]["baseline"]
    assert god.biases_for(s, "physics") is None                       # nothing applied yet
    god.decide(db, s, kept[0]["id"], True, "admin")
    assert god.biases_for(s, "physics")[0] == "theory"
    assert all(m.get("duplicate") or m["kind"] != "priors" or m["scope"] != "physics" for m in god.propose(db, s))


def test_noise_is_not_kept_and_one_account_cannot_carry_it(tmp_path, monkeypatch):
    import random
    s, db = make(tmp_path)
    monkeypatch.setattr(god, "K", 1)
    rng = random.Random(3)
    keys = ["mechanism", "borrow", "contrarian", "simplify", "scale", "theory"]
    for k in range(60):                                  # the winner is random: no bias is really better
        db.run("INSERT INTO users(login, auth, created, research_consent) VALUES (?,'dev',?,1)", (f"u{k}", now()))
        four = rng.sample(keys, 4)
        add_study(db, f"{k:012x}", k + 1, "physics", four[0], losers=tuple(four[1:]))
    kept = [m for m in god.propose(db, s) if m.get("kind") == "priors" and m.get("verdict") == "kept"]
    assert kept == []
    # one account with 50 identical studies counts as three
    s2, db2 = make(tmp_path / "b")
    db2.run("INSERT INTO users(login, auth, created, research_consent) VALUES ('big','dev',?,1)", (now(),))
    for k in range(50):
        add_study(db2, f"{k:012x}", 1, "physics", "theory")
    assert len(god.studies(db2)) == 3


def test_a_proposal_that_does_not_beat_the_current_order_is_reverted(tmp_path, monkeypatch):
    s, db = make(tmp_path)
    db.run("INSERT INTO users(login, auth, created, research_consent) VALUES ('yes','dev',?,1)", (now(),))
    for k in range(40):           # the default first bias already wins everywhere: nothing better to propose
        add_study(db, f"{k:012x}", 1, "physics", "mechanism", losers=("theory", "borrow", "contrarian"))
    monkeypatch.setattr(god, "K", 1)
    made = [m for m in god.propose(db, s) if m.get("kind") == "priors"]
    assert all(m["verdict"] == "reverted" for m in made)
    assert db.one("SELECT COUNT(*) AS n FROM god_proposals WHERE kind='priors' AND status='awaiting_review'")["n"] == 0
