"""What a first-time visitor meets: an explanation of the site, honest empty states, pages for every
mistake, a way to ask for an invitation, and the guards a public site needs (headers, request budgets,
body size)."""
import re

from conftest import sign_in

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"


def test_how_page_explains_the_site_and_the_review_in_the_owners_words(make_client):
    c = make_client(accept_threshold=7.5, soundness_floor=6.5)
    html = c.get("/how").text
    for part in ('id="made"', 'id="review"', 'id="read"', 'id="start"', 'id="trust"', "No human expert has checked them", 'href="/library',
                 "Stemma is a panel of rigorous reviewers that score your paper from 1 to 10 for 6 things: novelty, contribution, "
                 "soundness, significance, baselines, clarity.",
                 "runs the experiments again itself", "within the reported error", "What the labels mean"):
        assert part in html, part
    review = html[html.index('id="review"'):html.index("What the labels mean")]
    for gone in ("Every paper is read by", "fixed rule", "or higher", "area chair", "The bar is high on purpose"):
        assert gone not in review, gone
    assert "<strong>0</strong> papers submitted" in html
    assert "/how</loc>" in c.get("/sitemap.xml").text
    assert c.get("/about").status_code == 404                              # still gone: /how is the one explanation


def test_unknown_addresses_and_bad_values_get_a_page_not_raw_json(client):
    r = client.get("/no/such/page", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Nothing here" in r.text and "There is no page at this address." in r.text and 'href="/library"' in r.text
    r = client.get("/library?page_n=abc", headers={"accept": "text/html"})
    assert r.status_code == 400 and "page_n" in r.text and "<h1>" in r.text and "detail" not in r.text
    assert client.get("/api/v1/nope").json() == {"error": "Not Found"}     # the API keeps answering in JSON
    r = client.get("/api/v1/papers?limit=abc")                             # the API keeps FastAPI's status and detail list
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["query", "limit"] and "limit" in r.json()["error"]
    assert "immutable" not in client.get("/static/nothing.css?v=1").headers.get("cache-control", "")
    assert client.get("/library?page_n=99999999999999999999").status_code == 200       # a huge page number is an empty page, not a fault
    assert client.get("/favicon.ico").status_code == 200


def test_every_page_carries_the_browser_guards(client):
    r = client.get("/")
    h = r.headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "SAMEORIGIN" and "referrer-policy" in h
    csp = h["content-security-policy"]
    nonce = re.search(r"script-src 'self' 'nonce-([^']+)'", csp).group(1)
    assert "unsafe-inline" not in csp and "frame-ancestors 'self'" in csp and "object-src 'none'" in csp
    scripts = re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*type=\"application/)([^>]*)>", r.text)
    assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)       # every inline script is allowed by this response's nonce
    assert client.get("/").headers["content-security-policy"] != csp        # a fresh nonce each time
    assert "strict-transport-security" not in h                            # only when the site is served over https
    assert "immutable" in client.get("/static/style.css?v=1").headers["cache-control"]
    assert client.get("/static/../app.py").status_code == 404 and client.get("/static/..%2fapp.py").status_code == 404
    sign_in(client)
    assert client.get("/projects").headers["cache-control"] == "private, no-store"


def test_https_site_sends_hsts(make_client):
    assert "max-age" in make_client(cookie_secure=True).get("/library").headers["strict-transport-security"]


def test_api_docs_list_only_the_public_read_api(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/papers" in paths and "/api/v1/ontology" in paths
    assert not [p for p in paths if p.startswith(("/auth", "/api/projects", "/api/credits", "/start", "/access", "/p/"))]


def test_request_budget_per_address(make_client):
    c = make_client(rate_read=5, rate_write=2)
    assert [c.get("/library").status_code for _ in range(6)] == [200] * 5 + [429]
    r = c.get("/library", headers={"accept": "text/html"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "Slow down" in r.text
    assert "content-security-policy" in r.headers and r.headers["x-frame-options"] == "SAMEORIGIN"     # the refusal is guarded too
    from fastapi.testclient import TestClient
    at = lambda address: TestClient(c.app_ref, base_url="http://testserver", client=(address, 50000))      # the address the server sees
    v6 = [at(f"2001:db8:1:2::{i:x}").get("/library").status_code for i in range(1, 8)]
    assert v6 == [200] * 5 + [429] * 2                                       # one budget for a whole IPv6 /64
    assert c.get("/api/v1/papers").json()["error"].startswith("Too many requests")
    assert c.get("/static/style.css").status_code == 200 and c.get("/healthz").status_code == 200       # not counted
    other = at("203.0.113.9")                                                # another visitor has their own budget
    assert other.get("/library").status_code == 200
    assert [other.post("/access", data={"email": "x"}, follow_redirects=False).status_code for _ in range(3)] == [303, 303, 429]
    assert c.get("/library", headers={"cf-connecting-ip": "198.51.100.7"}).status_code == 429       # a typed header buys no new budget


def test_oversized_bodies_are_refused(client):
    sign_in(client)
    assert client.post("/api/projects", json={"seed": "x" * 200_000}).status_code == 413
    assert client.post("/start", data={"seed": "x" * 200_000}, follow_redirects=False).status_code == 413
    chunks = (b"x" * 30_000 for _ in range(6))                              # no declared length
    assert client.post("/api/projects", content=chunks, headers={"content-type": "application/json"}).status_code == 413


def test_a_visitor_who_cannot_sign_in_is_offered_an_invitation(make_client):
    c = make_client(login="stranger", allowed_users={"mihir-chauhan"})     # invite-only, and no public sign-in configured
    home = c.get("/").text
    assert "by invitation" not in home and "Reading is open to everyone" not in home and "You will log in next" not in home
    r = c.post("/start", data={"seed": SEED}, follow_redirects=False)
    assert r.headers["location"] == "/access"
    page = c.get("/access").text
    assert SEED in page and 'name="email"' in page and 'type="email"' in page       # the idea they typed is carried over
    assert c.post("/access", data={"email": "not-an-address", "idea": SEED}, follow_redirects=False).headers["location"] == "/access?error=email"
    assert "does not look like an email address" in c.get("/access?error=email").text
    r = c.post("/access", data={"email": "Ada@Example.org", "idea": SEED}, follow_redirects=False)
    assert r.headers["location"] == "/access?sent=1" and "You are on the list" in c.get("/access?sent=1").text
    sent = c.get("/access?sent=1").text
    assert "Thank you. Your request is saved and we will email you if you have been accepted at your email listed." in sent
    assert 'In the meantime the <a href="/library">library</a> is open: every paper, its code and its reviews.' in sent
    assert "Stemma is currently invite-only, we will email you if you have been accepted" in page and "needs no account" not in page
    assert "write to you when there is a place" not in page + sent
    db = c.app_ref.state.db
    assert [(x["email"], x["idea"]) for x in db.all("SELECT email, idea FROM access_requests")] == [("ada@example.org", SEED)]
    c.post("/access", data={"email": "ada@example.org", "idea": ""})        # asking again keeps one row and the idea
    assert [(x["email"], x["idea"]) for x in db.all("SELECT email, idea FROM access_requests")] == [("ada@example.org", SEED)]
    c.post("/access", data={"email": "bot@example.org", "website": "http://spam"})   # the hidden field: stored nowhere
    assert db.one("SELECT COUNT(*) AS n FROM access_requests")["n"] == 1
    assert c.post("/access", data={"email": "a@b.co"}, headers={"origin": "https://evil.example"}).status_code == 403
    login = c.get("/login").text
    assert "README" not in login and "OAuth" not in login
    assert 'Don\'t have an access code? <a href="/access">Ask for an invitation</a>' in login
    for gone in ("For the person who runs this site", "You do not need an account", "invite-only for now"):
        assert gone not in login, gone


def test_access_requests_are_limited_per_address_and_listed_by_the_cli(make_client, settings, monkeypatch, capsys):
    c = make_client()
    for i in range(5):
        assert c.post("/access", data={"email": f"p{i}@example.org"}, follow_redirects=False).headers["location"] == "/access?sent=1"
    assert c.post("/access", data={"email": "p6@example.org"}, follow_redirects=False).headers["location"] == "/access?error=busy"
    from rhweb import cli
    monkeypatch.setenv("RH_DATA_DIR", str(settings.data_dir))
    cli.main(["requests"])
    out = capsys.readouterr().out
    assert "p0@example.org" in out and "p6@example.org" not in out and "5 requests" in out


def test_a_library_whose_papers_are_all_hidden_by_the_filter_says_so(client, settings):
    db = client.app_ref.state.db
    for i, status in enumerate(("rejected", "rejected_final"), 1):
        db.run("INSERT INTO papers(id, title, abstract, authors, field, status, ai, published_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
               (f"lib-2610-0000{i}", f"Momentum study {i}", "An abstract about momentum.", '[{"name": "Onyx-67X"}]', "ml-theory-optimization",
                status, '{"backend": "claude"}', "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"))
    html = client.get("/library").text
    assert "No papers have been published yet" not in html
    assert "2 submitted papers were reviewed and not accepted" in html and 'href="/library?status=all"' in html
    assert "has been accepted yet" in client.get("/library?status=accepted").text
    assert "Momentum study 1" in client.get("/library?status=all").text
    html = client.get("/library?q=momentum").text                            # a search that only matches hidden papers points at them
    assert 'href="/library?status=all&amp;q=momentum"' in html or 'href="/library?status=all&q=momentum"' in html
    assert "No papers match" in client.get("/library?status=all&q=zzzz").text
    assert "<strong>2</strong> papers submitted, <strong>0</strong> accepted" in client.get("/how").text


def test_search_order_and_pages_match_a_full_scan(client):
    """The listing reads one page of rows; what it returns must be what scoring every row would give."""
    import re as _re

    from rhweb import library
    db, settings = client.app_ref.state.db, client.app_ref.state.settings
    words = ["momentum", "robot", "graph", "pendulum", "transformer"]
    for i in range(1, 38):
        title = f"{words[i % 5].capitalize()} study {i}" + (" with momentum" if i % 7 == 0 else "")
        db.run("INSERT INTO papers(id, title, abstract, authors, field, subfield, keywords, status, ai, published_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (f"lib-2610-{i:05d}", title, f"We study {words[(i + 1) % 5]} and {words[(i + 2) % 5]}.", '[{"name": "Onyx-67X"}]',
                ("robotics", "physics")[i % 2], "", f'["{words[(i + 3) % 5]}"]', ("accepted", "rejected", "submitted")[i % 3], '{"backend": "claude"}',
                f"2026-10-{1 + i % 9:02d}T00:00:00Z", "2026-10-01T00:00:00Z"))

    def full_scan(q, field, status):
        rows = [r for r in db.all("SELECT * FROM papers ORDER BY published_at DESC, id DESC")
                if (not field or r["field"] == field) and (status == "all" or (status == "accepted" and r["status"] == "accepted")
                                                             or (not status and r["status"] != "rejected"))]
        terms = [t for t in _re.sub(r"[^a-z0-9]+", " ", q.lower()).split() if len(t) > 1]
        if not terms:
            return [r["id"] for r in rows]
        scored = []
        for r in rows:
            title, body = r["title"].lower(), " ".join([r["abstract"], " ".join(r["keywords"] or []), r["field"] or "", r["subfield"] or ""]).lower()
            score = sum(3 * title.count(t) + body.count(t) for t in terms) + (5 if all(t in title or t in body for t in terms) else 0)
            if score > 0:
                scored.append((score, r["id"]))
        return [i for _, i in sorted(scored, key=lambda x: (-x[0], x[1]))]

    for q in ("", "momentum", "robot graph", "momentum study", "x", "nothing-matches-this"):
        for field in ("", "robotics"):
            for status in ("", "accepted", "all"):
                want = full_scan(q, field, status)
                for limit, offset in ((10, 0), (10, 10), (7, 5), (100, 0), (5, 1000)):
                    rows, total = library.list_papers(db, settings, q=q, field=field, status=status, limit=limit, offset=offset)
                    assert total == len(want) and [r["id"] for r in rows] == want[offset:offset + limit], (q, field, status, limit, offset)
    assert library.count_papers(db, settings, "all") == 37


def test_the_blueprint_lets_in_the_owner_and_one_beta_tester_and_nobody_else(make_client):
    """The deployed allow-list (render.yaml) names the owner and one beta tester. The tester may start studies,
    a stranger still may not, and the 500 credits the owner gave the tester by hand are not given again."""
    from pathlib import Path

    import yaml

    from rhweb.config import load_settings
    env = {v["key"]: v["value"] for v in yaml.safe_load((Path(__file__).resolve().parents[1] / "render.yaml").read_text())["services"][0]["envVars"] if "value" in v}
    allowed = load_settings(env).allowed_users
    assert allowed == {"mihir-chauhan", "avikam-chauhan"}

    c = make_client(login="avikam-chauhan", allowed_users=allowed, signup_credits=500)
    db, ledger, can_run = c.app_ref.state.db, c.app_ref.state.ledger, c.app_ref.state.can_run
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('avikam-chauhan', 'avikam-chauhan', 'github', 0)")
    uid = db.one("SELECT id FROM users WHERE login='avikam-chauhan'")["id"]
    ledger.add(uid, 500, "grant", note="manual grant by Mihir")
    assert can_run({"login": "Avikam-Chauhan", "session_auth": "github"})
    assert not can_run({"login": "stranger", "session_auth": "github"})
    sign_in(c)                                            # signing in runs the welcome grant; it finds the manual one
    assert ledger.balance(uid) == 500
    assert db.one("SELECT COUNT(*) AS n FROM ledger WHERE user_id=?", (uid,))["n"] == 1
