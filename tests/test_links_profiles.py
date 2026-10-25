"""The library graph (forks, citations, improvements), profile handles that never carry an email, the demo library's
guard, and account deletion taking the swarm records and the graph edges along."""
import json

from rhweb import demo, links, profiles
from rhweb.config import load_settings
from rhweb.db import DB, now


def test_handles_are_short_stable_and_unique():
    taken = set()
    a = links.handle("A Pipeline Demonstration: Heavy-Ball Momentum on Ill-Conditioned Least Squares", "lib-2610-00001", taken)
    b = links.handle("A Pipeline Demonstration: Heavy-Ball Momentum on Ill-Conditioned Least Squares", "lib-2610-00002", taken)
    assert a != b and len(a) <= 30 and "Heavy" in a + b
    assert links.handle("LLM", "lib-2610-00009") == "LLM"


def test_profile_handle_never_contains_an_email(tmp_path):
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "d"), "RH_AGENT": "mock"})
    db = DB(s.data_dir / "platform.db")
    db.run("INSERT INTO users(login, name, auth, provider, created) VALUES ('ada.lovelace--g','Ada','google','google',?)", (now(),))
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('octocat','Octo','github',?)", (now(),))
    g = db.one("SELECT * FROM users WHERE login='ada.lovelace--g'")
    h = profiles.handle(s, g)
    assert "ada" not in h and profiles.ANON.fullmatch(h) and profiles.find(db, s, h)["id"] == g["id"]
    gh = db.one("SELECT * FROM users WHERE login='octocat'")
    assert profiles.handle(s, gh) == "octocat" and profiles.find(db, s, "octocat")["id"] == gh["id"]
    assert profiles.find(db, s, "ada.lovelace--g") is None            # the login itself is not an address of the page
    assert profiles.page_data(db, s, g, None) is None                  # no public paper: no public page
    assert profiles.page_data(db, s, g, g)["own"] is True             # but its owner sees it
    db.run("INSERT INTO users(login, name, auth, provider, created) VALUES ('john.q.smith1987--e','john.q.smith1987','email','email',?)", (now(),))
    e = db.one("SELECT * FROM users WHERE login='john.q.smith1987--e'")
    assert profiles.public_name(e) == "" and profiles.public_name(g) == "Ada" and profiles.public_name(gh) == "Octo"


def test_demo_library_never_on_the_real_site(monkeypatch):
    monkeypatch.setenv("RH_DEMO_SEED", "1")
    real = load_settings({"RH_AGENT": "mock", "RH_ENV_LABEL": "Staging", "RH_PUBLIC_URL": "https://stemma.pub"})
    staging = load_settings({"RH_AGENT": "mock", "RH_ENV_LABEL": "Staging", "RH_PUBLIC_URL": "https://staging.stemma.pub"})
    model = load_settings({"RH_AGENT": "claude", "RH_ENV_LABEL": "Staging", "RH_PUBLIC_URL": "https://staging.stemma.pub"})
    nolabel = load_settings({"RH_AGENT": "mock", "RH_PUBLIC_URL": "https://staging.stemma.pub"})
    assert demo.allowed(staging) and not demo.allowed(real) and not demo.allowed(model) and not demo.allowed(nolabel)
    monkeypatch.delenv("RH_DEMO_SEED")
    assert not demo.allowed(staging)


def test_improves_needs_a_better_method_on_every_shared_task(tmp_path):
    import io
    import tarfile
    from types import SimpleNamespace
    settings = SimpleNamespace(library_dir=tmp_path / "lib")
    (settings.library_dir / "lib-2610-00001").mkdir(parents=True)
    raw = b"metrics:\n  steps: {higher_is_better: false}\n"          # the PARENT's direction decides
    with tarfile.open(settings.library_dir / "lib-2610-00001" / "source.tar.gz", "w:gz") as tf:
        info = tarfile.TarInfo("study/research.yaml")
        info.size = len(raw)
        tf.addfile(info, io.BytesIO(raw))
    (tmp_path / "research.yaml").write_text("metrics:\n  steps: {higher_is_better: true}\n")   # what the fork says: ignored
    parent = {"metrics": [{"kind": "method", "task": "a", "metric": "steps", "mean": 100.0},
                          {"kind": "method", "task": "b", "metric": "steps", "mean": 50.0}]}
    better = {"metrics": [{"kind": "method", "task": "a", "metric": "steps", "mean": 60.0},
                          {"kind": "method", "task": "b", "metric": "steps", "mean": 40.0}]}
    mixed = {"metrics": [{"kind": "method", "task": "a", "metric": "steps", "mean": 60.0},
                         {"kind": "method", "task": "b", "metric": "steps", "mean": 70.0}]}
    parent["id"] = "lib-2610-00001"
    assert links.improves(better, parent, tmp_path, settings) and links.improves(mixed, parent, tmp_path, settings) is None


def test_research_consent_turns_on_only_with_a_real_true(make_client):
    from conftest import sign_in
    c = make_client()
    sign_in(c)
    for bad in ("false", "true", 1, "yes", None):
        assert c.post("/api/account/research-consent", json={"consent": bad}).json()["consent"] is False
    assert c.post("/api/account/research-consent", json={"consent": True}).json()["consent"] is True


def test_graph_cluster_labels_are_short():
    assert links.short_name("Machine learning for chemistry and materials science") == "Chemistry and materials science"
    assert links.short_name("Machine learning theory, optimisation and reliability") == "Optimisation and reliability"
    assert len(links.short_name("Natural language processing and large language models")) <= 32
