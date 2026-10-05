"""What a first-time visitor meets: an explanation of the site, honest empty states, pages for every
mistake, a way to ask for an invitation, and the guards a public site needs (headers, request budgets,
body size)."""
import re

from conftest import sign_in

SEED = "Does heavy-ball momentum help on badly conditioned least squares problems?"


def test_how_page_explains_the_site_with_the_configured_rule(make_client):
    c = make_client(accept_threshold=7.5, soundness_floor=6.5)
    html = c.get("/how").text
    for part in ('id="made"', 'id="review"', 'id="read"', 'id="start"', 'id="trust"', "7.5 or higher", "soundness not below 6.5",
                 "No human expert has checked them", "Anthropic and OpenAI", 'href="/library'):
        assert part in html, part
    assert "<strong>0</strong> papers submitted" in html
    assert "/how</loc>" in c.get("/sitemap.xml").text
    assert c.get("/about").status_code == 404                              # still gone: /how is the one explanation


def test_unknown_addresses_and_bad_values_get_a_page_not_raw_json(client):
    r = client.get("/no/such/page", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Nothing here" in r.text and "There is no page at this address." in r.text and 'href="/library"' in r.text
    r = client.get("/library?page_n=abc", headers={"accept": "text/html"})
    assert r.status_code == 400 and "page_n" in r.text and "<h1>" in r.text and "detail" not in r.text
    assert client.get("/api/v1/nope").json() == {"error": "Not Found"}     # the API keeps answering in JSON
    assert client.get("/api/v1/papers?limit=abc").status_code == 400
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
    assert c.get("/api/v1/papers").json()["error"].startswith("Too many requests")
    assert c.get("/static/style.css").status_code == 200 and c.get("/healthz").status_code == 200       # not counted
    other = {"cf-connecting-ip": "203.0.113.9"}                              # another visitor has their own budget
    assert c.get("/library", headers=other).status_code == 200
    assert [c.post("/access", data={"email": "x"}, headers=other, follow_redirects=False).status_code for _ in range(3)] == [303, 303, 429]


def test_oversized_bodies_are_refused(client):
    sign_in(client)
    assert client.post("/api/projects", json={"seed": "x" * 200_000}).status_code == 413
    assert client.post("/start", data={"seed": "x" * 200_000}, follow_redirects=False).status_code == 413
    chunks = (b"x" * 30_000 for _ in range(6))                              # no declared length
    assert client.post("/api/projects", content=chunks, headers={"content-type": "application/json"}).status_code == 413


def test_a_visitor_who_cannot_sign_in_is_offered_an_invitation(make_client):
    c = make_client(login="stranger", allowed_users={"mihir-chauhan"})     # invite-only, and no public sign-in configured
    home = c.get("/").text
    assert "Running a study is by invitation" in home and "You will log in next" not in home
    r = c.post("/start", data={"seed": SEED}, follow_redirects=False)
    assert r.headers["location"] == "/access"
    page = c.get("/access").text
    assert SEED in page and 'name="email"' in page and 'type="email"' in page       # the idea they typed is carried over
    assert c.post("/access", data={"email": "not-an-address", "idea": SEED}, follow_redirects=False).headers["location"] == "/access?error=email"
    assert "does not look like an email address" in c.get("/access?error=email").text
    r = c.post("/access", data={"email": "Ada@Example.org", "idea": SEED}, follow_redirects=False)
    assert r.headers["location"] == "/access?sent=1" and "You are on the list" in c.get("/access?sent=1").text
    db = c.app_ref.state.db
    assert [(x["email"], x["idea"]) for x in db.all("SELECT email, idea FROM access_requests")] == [("ada@example.org", SEED)]
    c.post("/access", data={"email": "ada@example.org", "idea": ""})        # asking again keeps one row and the idea
    assert [(x["email"], x["idea"]) for x in db.all("SELECT email, idea FROM access_requests")] == [("ada@example.org", SEED)]
    c.post("/access", data={"email": "bot@example.org", "website": "http://spam"})   # the hidden field: stored nowhere
    assert db.one("SELECT COUNT(*) AS n FROM access_requests")["n"] == 1
    assert c.post("/access", data={"email": "a@b.co"}, headers={"origin": "https://evil.example"}).status_code == 403
    login = c.get("/login").text
    assert "README" not in login and "OAuth" not in login and 'href="/access"' in login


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
