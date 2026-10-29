"""The web application: prompt box, project pages, sign-in, credits, library and machine-readable
endpoints. `create_app()` wires settings, storage, the agent backend and the background runner."""
from __future__ import annotations

import asyncio
import gzip
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from email.utils import parseaddr
from collections import deque
from contextlib import asynccontextmanager
from html import escape as html_escape
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from rh import knowledge

from . import admin, agents, billing, blind, compute, github, google, invites, library, mail, mirror, security, track, venue
from . import account, emailpin, modelstatus, ontology, pennames
from . import links, media, profiles
from . import swarm as swarm_view
from .agent import backends, gitcred, limits
from .agent.backends import make_backend
from .config import Settings, load_settings
from .db import DB, now
from .pipeline import STATIONS, Runner, platform_checks, transcript_in_history
from .queue import QueueFull

HERE = Path(__file__).resolve().parent
STATION_LABELS = {"clarify": "Clarify", "brief": "Brief", "repo": "Repository", "literature": "Literature",
                  "experiments": "Experiments", "results": "Results", "paper": "Paper", "publish": "Publish"}
EXAMPLE_SEEDS = [                       # (field, seed): the home page shows them in this order
    ("Physics", "Does a physics-informed loss help a neural network extrapolate a damped pendulum beyond its training window?"),
    ("CS + ML", "Can a small transformer learn modular arithmetic faster with a curriculum on operand size?"),
    ("Bio", "Do protein language model embeddings predict the effect of point mutations better than a substitution matrix?"),
    ("Chemistry", "Does a small graph neural network beat fingerprints with a random forest at predicting molecule solubility?"),
]
MAX_SEED = 4000
MAX_BODY = 100_000                     # bytes a request may send: every form and JSON body here is small
EMAIL = re.compile(r"[^@\s\x00-\x1f\x7f]{1,64}@[^@\s.\x00-\x1f\x7f]{1,63}(\.[^@\s.\x00-\x1f\x7f]{1,63})+")
LOGIN_ERRORS = {"github": "GitHub sign-in failed. Try again.", "google": "Google sign-in failed. Try again.",
                "google_email": "That Google account has no verified email address.",
                "other_way": "That account signs in another way. Use the button you used the first time.", "attempts": "Too many attempts. Wait 15 minutes.", "attempts_day": "Too many attempts today. Try again tomorrow.",
                "code": "That owner code is not right.",
                "github_expired": "Your GitHub sign-in has expired or was revoked. Sign in with GitHub again to start research."}       # /login?error=<key>: the page never prints a sentence from the address
log = logging.getLogger("rhweb")
GITHUB_RELOGIN = "/login?error=github_expired"
GITHUB_EXPIRED = ("Your GitHub sign-in has expired or was revoked, and the study's repository is made with it. "
                  "Sign in with GitHub again to start research.")


class BodyLimit:
    """Refuses a request body larger than `limit` bytes, whether or not it declares its length."""

    def __init__(self, app, limit: int = MAX_BODY, larger: list | None = None):
        self.app, self.default, self.larger = app, limit, larger or []      # larger: [(compiled path pattern, bytes)], first match wins

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        limit = next((n for rx, n in self.larger if rx.fullmatch(scope.get("path") or "")), self.default)
        return await self._limited(scope, receive, send, limit)

    async def _limited(self, scope, receive, send, limit: int):
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            return await PlainTextResponse("That request is too large.", status_code=413)(scope, receive, send)
        seen = 0

        async def counted():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise HTTPException(413, "That request is too large.")
            return message

        await self.app(scope, counted, send)


class RateLimit:
    """Requests per minute per address, kept in memory: one budget for reading and a smaller one for
    anything that changes state. A limit of 0 turns that budget off."""

    def __init__(self, read: int, write: int, window: float = 60.0):
        self.limits, self.window = {"read": read, "write": write}, window
        self.hits: dict[tuple[str, str], deque] = {}
        self.lock, self.purged = threading.Lock(), 0.0

    def retry_after(self, ip: str, kind: str) -> int:
        """0 when the request may go ahead (and is counted); otherwise the seconds to wait."""
        limit = self.limits[kind]
        if limit <= 0:
            return 0
        t = time.monotonic()
        if ":" in ip:                                     # IPv6: one budget for the /64 a single customer holds
            ip = ":".join(ip.split(":")[:4])
        with self.lock:
            if len(self.hits) > 20000 and t - self.purged > 5:      # many addresses at once: forget the idle ones, now and then
                self.purged = t
                for k in [k for k, q in self.hits.items() if not q or t - q[-1] > self.window]:
                    del self.hits[k]
            q = self.hits.setdefault((ip, kind), deque())
            while q and t - q[0] > self.window:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(self.window - (t - q[0])) + 1)
            q.append(t)
        return 0


def create_app(settings: Settings | None = None, backend=None, github_for=None, resolver=None, dev_identity=None) -> FastAPI:
    s = settings or load_settings()
    billing.MODEL_PRICE_MULT = float(getattr(s, "model_price_mult", 0.33))      # what a run's model usage costs, in credits
    db = DB(s.db_path)
    if s.pen_names:                                     # a stored byline that names no person gets its pen name (once; the same each time)
        renamed = pennames.apply(db, s)
        print(f"pen names: {len(renamed)} byline(s) renamed", flush=True)
    backend = backend or make_backend(s)
    fernet = Fernet(s.token_key.encode())

    def default_github_for(user: dict):
        if user.get("provider") in github.HOSTED_PROVIDERS:     # no GitHub of their own: the platform's account keeps the repositories
            if s.hosted_github_owner and s.hosted_github_token:
                return github.HostedGitHub(s.hosted_github_token, s.hosted_github_owner, user["login"], s.hosted_github_prefix)
            return None
        if user["auth"] == "dev":
            tok = github.gh_cli_token()
        else:
            tok = stored_token(user)
            if tok and user.get("token_expires") and user["token_expires"] < time.time() + 60:
                tok = renewed_token(user)       # an expiring token (GitHub App user token) that has run out: renewed, or gone
        return github.GitHub(tok) if tok else None

    def stored_token(user: dict) -> str | None:
        try:
            return fernet.decrypt(user["token_enc"].encode()).decode() if user.get("token_enc") else None
        except InvalidToken:
            return None

    def forget_github(uid: int) -> None:
        """The account's GitHub token is no good any more: it is dropped, so nothing tries it again and the next start
        asks for a new sign-in (github_gone)."""
        db.run("UPDATE users SET token_enc=NULL, token_expires=NULL, refresh_enc=NULL WHERE id=?", (uid,))

    renew_lock = threading.Lock()           # a refresh token is good once: one renewal at a time, from the row as it is now

    def renewed_token(user: dict) -> str | None:
        """A fresh token for an expired one, kept in place of the old; None (and the token dropped) when there is no
        refresh token or GitHub refuses it. A GitHub that cannot be reached keeps the old one for the next try (the
        check then finds GitHub unreachable, which holds nobody up, or the token refused)."""
        with renew_lock:
            now_row = db.one("SELECT * FROM users WHERE id=?", (user["id"],)) or {}
            if now_row.get("token_enc") != user.get("token_enc") and now_row.get("token_enc"):
                return stored_token(now_row)    # renewed meanwhile by another request
            return _renew(now_row or user)

    def _renew(user: dict) -> str | None:
        try:
            ref = fernet.decrypt(user["refresh_enc"].encode()).decode() if user.get("refresh_enc") else None
        except InvalidToken:
            ref = None
        if not ref or not s.github_client_id:
            forget_github(user["id"])
            return None
        try:
            tok = github.refresh(s.github_client_id, s.github_client_secret, ref)
        except github.GitHubAuthError:
            log.info("github: the sign-in of %s could not be renewed; it signs in again", user["login"])
            forget_github(user["id"])
            return None
        except github.GitHubError as e:
            log.warning("github: renewing the sign-in of %s: %s", user["login"], e)
            return stored_token(user)
        db.run("UPDATE users SET token_enc=?, token_expires=?, refresh_enc=? WHERE id=?",
               (fernet.encrypt(tok.encode()).decode(), tok.expires_at,
                fernet.encrypt(tok.refresh_token.encode()).decode() if tok.refresh_token else None, user["id"]))
        return str(tok)

    gh_for = github_for or default_github_for

    def own_github(user: dict) -> bool:
        """Whether the account's studies are kept in its own GitHub account, made with its own token. Not a Google or
        email account (the platform's account keeps theirs) and not the owner's code session (this machine's `gh`)."""
        return user.get("provider") not in github.HOSTED_PROVIDERS and user.get("auth") == "github"

    def github_gone(user: dict) -> bool:
        """Without asking GitHub: the account needs its own GitHub and has no token that could work (dropped after
        GitHub refused it, or run out with nothing to renew it)."""
        if not own_github(user):
            return False
        if not user.get("token_enc"):
            return True
        return bool(user.get("token_expires")) and user["token_expires"] < time.time() and not user.get("refresh_enc")

    def github_lapsed(user: dict) -> bool:
        """Asking GitHub (GET /user): the account needs its own GitHub and its sign-in no longer works. A GitHub that
        cannot be asked right now does not hold the person up; a token it refuses does."""
        if not own_github(user):
            return False
        gh = gh_for(user)
        if gh is None:
            return True
        check = getattr(gh, "check", None)
        if check is None:                       # a stand-in client: nothing to ask
            return False
        ok = check()
        if ok is None:
            log.warning("github: could not check the sign-in of %s; letting the start through", user["login"])
        return ok is False
    # RH_EXECUTOR=remote: the model CLIs and everything that runs model-written code are on another machine, which
    # calls this one for its work (rhweb/remote.py). This server then refuses to run such commands itself.
    rem = None
    if s.executor == "remote":
        from . import remote as remote_mod
        from .remote_backend import RemoteBackend, remote_panel
        rem = remote_mod.Remote(db, s)
        rem.sweep()
        backend = RemoteBackend(rem, s, name=backend.name)
    backends.refuse_local("this site hands model work to its executor" if rem is not None else None)
    runner = Runner(s, db, backend, gh_for, resolver)
    runner.forget_github = forget_github           # a run that GitHub refused drops the token: the next start asks for a sign-in
    if rem is not None and s.agent_backend != "mock":           # (the demo panel is fixed scores: nothing to hand over)
        runner.make_panel = lambda: remote_panel(rem, s)
    ledger = billing.Ledger(db)
    account.ensure(db)
    ledger.apply_pending_grants(account.without_deleted(db, s.token_key, s.pending_grants))   # the owner's grants from the settings: each once, ever (none for a deleted account)
    venue.rv.review_settings(s)                         # a threshold or rule that cannot be read stops the start, not a later review
    if s.redecide:                                      # the rule changed: stored rounds are decided again from their stored reviews
        moved = venue.redecide(db, s)
        print(f"redecide: {len(moved)} decided again, {sum(1 for m in moved if m['from'] != m['to'])} changed status "
              f"({sum(1 for m in moved if m['to'] == 'accepted' and m['from'] != 'accepted')} now accepted)", flush=True)
    checkout = billing.TestCheckout(ledger)
    stripe = billing.StripeCheckout(ledger, s.stripe_secret_key, s.stripe_webhook_secret, s.stripe_live, tax=s.stripe_tax,
                                    publishable_key=s.stripe_publishable_key)
    if s.stripe_secret_key and not stripe.ready:
        log.warning("Stripe is not switched on: %s", "a live key needs RH_STRIPE_LIVE=1" if s.stripe_webhook_secret else "RH_STRIPE_WEBHOOK_SECRET is missing")
    elif stripe.ready and not stripe.inpage:
        log.warning("Stripe is on but no credits can be bought on the site: RH_STRIPE_PUBLISHABLE_KEY is %s",
                    "missing" if not s.stripe_publishable_key else "not of the same mode as the secret key")
    publish_lock = threading.Lock()
    sessions = security.Sessions(db)                     # signed-in browsers: signing out ends them on the server

    def expire_github(request: Request, user: dict, back: str) -> None:
        """GitHub refused the account's token: drop it and end the account's sessions, so that the next thing the person
        does is sign in with GitHub again, and then lands on `back`."""
        forget_github(user["id"])
        sessions.close_all(user["id"])
        request.session.pop("sid", None)
        request.session["next"] = security.safe_next(back)
        security.audit("github_expired", request, login=user["login"])

    def relogin(request: Request, user: dict, back: str) -> JSONResponse:
        expire_github(request, user, back)
        return JSONResponse({"error": GITHUB_EXPIRED, "login": GITHUB_RELOGIN}, status_code=401)
    quotas = security.Quotas(db, {"study": s.daily_studies, "chat": s.daily_chats, "revision": s.daily_revisions,
                                  "checkout": s.daily_checkouts, "card": s.daily_card_checkouts, "start": s.daily_starts}, max_active=s.max_active_studies,
                             exempt=s.quota_exempt)
    kept = security.Kept(s.cache_ttl)                    # costly signed-out answers, built once per cache_ttl seconds (BL-2)
    user_lock = threading.Lock()                         # one account per login: two first sign-ins at once make one row

    def registry() -> dict:
        """The knowledge registry (a folder of YAML files, parsed): read at most once per cache_ttl."""
        return kept.get("registry", knowledge.load_all)

    def kept_body(request: Request, key, make, media_type: str = "application/json", headers: dict | None = None) -> Response:
        """A public answer that is the same for everyone, from the short-lived store. `make` returns the
        object (sent as JSON), or the text or bytes as they are to be sent. The compressed form is kept
        with it: compressing several hundred kilobytes again for every request costs more than building them."""
        def build() -> tuple[bytes, bytes | None]:
            out = make()
            raw = out if isinstance(out, bytes) else out.encode() if isinstance(out, str) else JSONResponse(out).body
            return raw, gzip.compress(raw, 6) if len(raw) >= 1000 else None

        raw, packed = kept.get(key, build)
        headers = {**(headers or {}), "Vary": "Accept-Encoding"}
        if packed is not None and "gzip" in request.headers.get("accept-encoding", "").lower():
            return Response(packed, media_type=media_type, headers={**headers, "Content-Encoding": "gzip"})
        return Response(raw, media_type=media_type, headers=headers)
    security.lock_down(s.data_dir)
    backends.protect(security.protected_paths(s.data_dir))     # the agents' sandbox refuses them this server's keys and database
    if rem is None:
        agents.check_host(s)                                   # the container: prove the per-study users hold, or studies are refused
    pending_seeds: dict[str, tuple[str, float]] = {}     # ticket -> (seed typed before sign-in, when)
    chat_lock, chatting = threading.Lock(), set()        # one assistant answer at a time per study
    publishing: set[str] = set()                         # studies whose publication is being verified right now

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        log.info("%s; %d run(s) at once", limits.describe(s), s.max_concurrent_jobs)
        gitcred.sweep(s)                       # a run's GitHub login a dead server left behind: no run is going, none is in use
        runner.resume_interrupted()            # runs that were in flight when the server stopped
        from . import demo
        demo.start(_app)                       # a test copy only (RH_DEMO_SEED=1, the demo agent, an env label): a demo library
        yield
        runner.shutdown()                      # stop the agents with the server; their runs resume on the next start
        runner.queue.close()

    # `version` is the API's (the /api/v1 routes), not the software's: nothing served names a release of this code or of
    # the framework under it. The explorer page is ours (api_docs below), built from files this site serves itself.
    app = FastAPI(title=f"{s.brand} API", version="1", docs_url=None, redoc_url=None, swagger_ui_oauth2_redirect_url=None, lifespan=lifespan,
                  description="Public, read-only API of the research library, plus the knowledge registry.")
    # a site whose address is https sends its cookie over https only and says so (HSTS), whatever RH_COOKIE_SECURE is
    secure = bool(s.cookie_secure) or s.public_url.lower().startswith("https://")
    app.add_middleware(SessionMiddleware, secret_key=s.session_secret, session_cookie="rh_session", same_site="lax",
                       https_only=secure, max_age=60 * 60 * 24 * 30)
    # an executor sends progress lines and, at the end of a job, the study's folder: those two addresses take more.
    # (They read nothing before the token is checked.)
    app.add_middleware(BodyLimit, larger=[(re.compile(r"/internal/executor/jobs/[0-9a-f]{32}/folder"), s.remote_max_mb * 2**20 + 2**20),
                                          (re.compile(r"/internal/executor/.*"), 2_000_000)] if s.executor == "remote" else None)
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    limiter = RateLimit(s.rate_read, s.rate_write)
    refusal_log = security.Budget(1, 60)                 # one log line per address per minute, however long the flood
    code_lock_log = security.Budget(1, 60)               # and one a minute while the owner code is locked for everyone
    PRIVATE = ("/p/", "/projects", "/credits", "/account", "/api/account", "/api/projects", "/api/credits", "/api/queue/", "/auth/", "/login", "/redeem",
               "/internal/")
    mailer = mail.Mailer(s)
    runner.mailer = mailer                               # a mail when a study ends (rhweb/notify.py)
    invites.configure(s.token_key)                       # the hashes of short codes are keyed with a secret that is not in the database
    emailpin.ensure(db)
    tracker = track.Tracker(db, s.token_key, admin.zone(s.admin_tz))             # scans of the printed codes, active accounts per day (the owner's dashboard)

    # RH_HOST_CHECK=0 switches the one-public-name rule off (for a proxy that rewrites the Host header)
    # Published files written before the blind rule (or before its last change) are rewritten once, in the background.
    # Until that is done no source snapshot is handed out: an old one names the machine it was made on.
    library_ready = threading.Event()
    if blind.library_is_blind(s.library_dir):
        library_ready.set()
    elif not any(s.library_dir.glob("lib-*")) if s.library_dir.is_dir() else True:
        s.library_dir.mkdir(parents=True, exist_ok=True)
        (s.library_dir / ".blind").write_text(f"{blind.FILES_VERSION}\n")
        library_ready.set()
    else:
        def rewrite_library():
            try:
                done = blind.blind_library(s.library_dir)
                log.info("library rewritten: %s", done)
            except Exception:
                log.exception("library rewrite failed")
            if blind.library_is_blind(s.library_dir):
                library_ready.set()
        threading.Thread(target=rewrite_library, name="blind-library", daemon=True).start()

    def snapshot_ready() -> None:
        if not library_ready.is_set():
            if blind.library_is_blind(s.library_dir):       # finished by another process (`rhweb blind`), or after this one's thread failed
                library_ready.set()
                return
            raise HTTPException(503, "This file is being prepared. Try again in a few minutes.")

    public_host = urlsplit(s.public_url).netloc.lower() if s.public_url and os.environ.get("RH_HOST_CHECK", "1") != "0" else ""

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """Every response: the per-address request budget, then the headers a browser needs to keep the
        page to itself (no framing by other sites, no scripts but ours, no sniffing)."""
        path = request.url.path
        forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
        local = not forwarded and client_ip(request) in ("127.0.0.1", "::1")
        # Through a tunnel or proxy there is one public name: any other name gets nothing of the site. /healthz stays
        # (it says {"ok": true} and nothing else): the watchdog asks it through the machine's own tunnel address.
        if public_host and forwarded and path != "/healthz":
            host = (request.headers.get("host") or "").strip().lower().rstrip(".")
            host = host.rsplit(":", 1)[0] if host.endswith((":443", ":80")) else host
            if host.rstrip(".") not in (public_host, "www." + public_host):
                return Response("Misdirected request.\n", status_code=421, media_type="text/plain",
                                headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
        # the executor calls often (a heartbeat per job); with its token it is not a visitor. Without it, it is one.
        from_executor = rem is not None and path.startswith("/internal/executor/") and remote_mod.token_ok(s, bearer(request))
        if not local and not from_executor and not path.startswith("/static/") and path != "/healthz":     # this machine's own tools are not counted
            wait = limiter.retry_after(client_ip(request), "read" if request.method in ("GET", "HEAD", "OPTIONS") else "write")
            if wait:
                if refusal_log.allow(client_ip(request)):
                    security.audit("rate_limit", request, wait=wait)
                message = f"Too many requests from your address. Try again in {wait} seconds."
                request.state.nonce = secrets.token_urlsafe(16)
                if path.startswith("/api/") or "text/html" not in request.headers.get("accept", ""):
                    return harden(request, JSONResponse({"error": message}, status_code=429, headers={"Retry-After": str(wait)}))
                return harden(request, HTMLResponse(PLAIN_PAGE.format(brand=s.brand, title="Slow down a little", message=message),
                                                    status_code=429, headers={"Retry-After": str(wait)}))
        request.state.nonce = secrets.token_urlsafe(16)
        return harden(request, await call_next(request))

    def bearer(request: Request) -> str:
        auth = request.headers.get("authorization", "")
        return auth[7:].strip() if auth[:7].lower() == "bearer " else ""

    def harden(request: Request, response):
        path, h = request.url.path, response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if secure:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if h.get("content-type", "").startswith("text/html") and not path.startswith("/api/docs"):
            h.setdefault("Content-Security-Policy",
                         f"default-src 'self'; script-src 'self' 'nonce-{request.state.nonce}' https://js.stripe.com https://*.js.stripe.com; "
                         "style-src 'self'; img-src 'self' data: https://*.stripe.com; font-src 'self'; connect-src 'self' https://api.stripe.com; "
                         "frame-src 'self' https://js.stripe.com https://*.js.stripe.com https://hooks.stripe.com; frame-ancestors 'self'; base-uri 'self'; "
                         "form-action 'self'; object-src 'none'")
        if path.startswith("/api/docs"):
            # the API explorer is a large third-party script (Swagger UI), served from this site's own /static/vendor so that
            # no other origin is involved. It still gets a page of its own with no identity: sandboxed (no cookies, no
            # same-site requests in a visitor's name, no pop-ups), its scripts limited to that file and the one inline
            # block carrying this response's nonce. A sandboxed page has no origin, so 'self' is spelled out as well.
            own = base_url(request)
            h["Content-Security-Policy"] = (f"sandbox allow-scripts; default-src 'none'; script-src 'self' {own} 'nonce-{request.state.nonce}'; "
                                            f"style-src 'self' {own} 'unsafe-inline'; img-src 'self' {own} data:; "
                                            f"connect-src 'self' {own}; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        elif path == "/openapi.json":
            h.setdefault("Access-Control-Allow-Origin", "*")       # public, read-only; the sandboxed explorer reads it
        if path.startswith("/static/"):
            if response.status_code == 200:
                h["Cache-Control"] = "public, max-age=31536000, immutable" if request.query_params.get("v") else "public, max-age=3600"
        elif path.startswith(PRIVATE) or request.cookies.get("rh_session") or "set-cookie" in h:
            h.setdefault("Cache-Control", "private, no-store")
        else:
            h.setdefault("Cache-Control", "no-cache")      # public pages and files: an edge cache asks again, so a correction is seen at once
        if path.startswith(PRIVATE):
            h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if h.get("content-type", "").startswith("application/pdf"):
            h.setdefault("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'")
        return response

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    tpl = Jinja2Templates(directory=str(HERE / "templates"))
    tpl.env.filters["status_label"] = library.status_label
    tpl.env.filters["http_url"] = security.http_url         # a link built from stored data opens a web address or nothing
    app.state.settings, app.state.db, app.state.runner, app.state.ledger = s, db, runner, ledger
    app.state.backend, app.state.resolver = backend, resolver

    # ------------------------------------------------------------------ helpers
    def base_url(request: Request) -> str:
        if s.public_url:
            return s.public_url
        # no canonical address configured: the request's own, and only in a form that is safe inside a link
        proto = request.headers.get("x-forwarded-proto")
        proto = proto if proto in ("http", "https") else request.url.scheme
        host = (security.clean_host(request.headers.get("x-forwarded-host")) or security.clean_host(request.headers.get("host"))
                or f"127.0.0.1:{request.url.port or 80}")
        return f"{proto}://{host}"

    def oauth_base(request: Request) -> str:
        """The address GitHub is asked to send a person back to. With a configured public address, that one.
        Without it, the request's own Host and only when it names this machine (or a host listed in
        RH_TRUSTED_HOSTS): X-Forwarded-Host is never followed here, a header anyone can send must not choose
        where a sign-in returns to. Any other host: the web flow is refused until RH_PUBLIC_URL is set."""
        if s.public_url:
            return s.public_url
        host = security.clean_host(request.headers.get("host")) or ""
        name = (host[:host.index("]") + 1] if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host).lower()
        if name not in s.trusted_hosts:
            security.audit("oauth_host_refused", request, host=host)
            raise HTTPException(400, "Sign-in is not available at this address.")
        proto = request.headers.get("x-forwarded-proto")
        return f"{proto if proto in ('http', 'https') else request.url.scheme}://{host}"

    def current_user(request: Request) -> dict | None:
        live = sessions.lookup(request.session.get("sid"))      # the cookie names a session; the server decides if it still exists
        u = db.one("SELECT * FROM users WHERE id=?", (live["user_id"],)) if live else None
        if u:
            u["session_auth"] = live["auth"]                    # how THIS session signed in: "dev" (owner code) or "github"
            tracker.touch(u["id"])
        return u

    def can_run(user: dict | None) -> bool:
        """Who may start compute: every signed-in account. Sign-up is open; credits and the daily limits
        (rhweb/billing.py, rhweb/security.py) bound what one account can spend."""
        return bool(user)

    app.state.can_run = can_run
    app.state.mailer = mailer

    def require_user(request: Request) -> dict:
        u = current_user(request)
        if not u:
            raise HTTPException(401, "Sign in first.")
        return u

    def check_origin(request: Request) -> None:
        """State-changing requests must come from this site (the session cookie is SameSite=Lax; this
        also rejects cross-site form posts)."""
        why = security.cross_site(request, s.public_url)
        if why:
            security.audit("cross_site_refused", request, by=why, origin=request.headers.get("origin", ""))
            raise HTTPException(403, "Cross-site request refused.")

    async def json_body(request: Request) -> dict:
        check_origin(request)
        # exactly JSON: a form or text/plain post is what another site can send without asking first
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Send JSON.")
        try:
            body = await request.json()
            json.dumps(body, ensure_ascii=False).encode("utf-8")       # text that cannot be stored (half a surrogate pair) is refused here
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid JSON.")
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected a JSON object.")
        return body

    def own_project(request: Request, pid: str) -> tuple[dict, dict]:
        u = require_user(request)
        p = db.project(pid) if re.fullmatch(r"[0-9a-f]{12}", pid or "") else None
        if not p or p["user_id"] != u["id"]:
            raise HTTPException(404, "No such project.")
        return u, p

    def spend(request: Request, u: dict, kind: str) -> None:
        """Count one action against the account's daily limit, or answer 429 with the reason."""
        try:
            quotas.take(u, kind)
        except security.QuotaExceeded as e:
            security.audit("quota", request, login=u["login"], kind=e.kind, limit=e.limit)
            raise HTTPException(429, str(e))

    def page(request: Request, name: str, status: int = 200, **ctx) -> HTMLResponse:
        u = current_user(request)
        ver = int(max(f.stat().st_mtime for f in (HERE / "static").glob("*.*")))   # cache-buster for css/js
        studies = db.all("SELECT id, title, seed, status, updated FROM projects WHERE user_id=? ORDER BY updated DESC LIMIT 60",
                         (u["id"],)) if u else []          # the signed-in person's studies, newest first (the sidebar)
        ctx.update(brand=s.brand, tagline=s.tagline, user=u, env_label=s.env_label, base=base_url(request), v=ver, studies=studies,
                   balance=ledger.balance(u["id"]) if u else None, can_run=can_run(u),
                   nonce=getattr(request.state, "nonce", ""))
        return tpl.TemplateResponse(request, name, ctx, status_code=status)

    def upsert_user(login: str, name: str | None, avatar: str | None, auth: str, token: str | None = None, source: str | None = None) -> dict:
        if not security.LOGIN.fullmatch(login or ""):         # the login becomes a folder name and a git identity
            security.audit("login_refused", None, reason="bad_login")
            raise HTTPException(400, "That account name cannot be used here.")
        # the GitHub token is what creates and pushes the study's repository; it is kept encrypted
        enc = fernet.encrypt(token.encode()).decode() if token else None
        expires, ref = getattr(token, "expires_at", None), getattr(token, "refresh_token", None)
        ref_enc = fernet.encrypt(ref.encode()).decode() if ref else None
        with user_lock:
            u = security.user_by_login(db, login)       # "Alice" and "alice" are one account, as they are at GitHub
            if u and u.get("provider") in github.HOSTED_PROVIDERS:     # (their logins have "--", which GitHub never gives: a second lock)
                security.audit("login_refused", None, reason="provider", login=login)
                raise HTTPException(409, LOGIN_ERRORS["other_way"])
            if u:
                db.run("UPDATE users SET name=?, avatar_url=?, auth=?, token_enc=? WHERE id=?",
                       (name or u["name"], avatar or u["avatar_url"], auth, enc if token else u["token_enc"], u["id"]))
                if token:                       # a new sign-in: its token's life replaces the old one's
                    db.run("UPDATE users SET token_expires=?, refresh_enc=? WHERE id=?", (expires, ref_enc, u["id"]))
            else:
                db.run("INSERT INTO users(login, name, avatar_url, auth, token_enc, created, source, provider, token_expires, refresh_enc) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (login, name, avatar, auth, enc, now(), source, "github" if auth == "github" else None, expires, ref_enc))
            new = u is None
            u = security.user_by_login(db, login)
        welcome({**u, "session_auth": auth})
        u["new"] = new
        return u

    def outside_user(provider: str, ext_id: str, name: str, picture: str, login: str, source: str | None) -> dict:
        """The account of a Google identity (its `sub`) or an email address (rhweb/emailpin.py): found by that alone,
        made under `login` the first time. Such an account has no token: its repositories are the platform's."""
        with user_lock:
            u = db.one("SELECT * FROM users WHERE provider=? AND ext_id=?", (provider, ext_id))
            if u:
                db.run("UPDATE users SET name=?, avatar_url=?, auth=? WHERE id=?", (name or u["name"], picture or u["avatar_url"], provider, u["id"]))
            else:
                if security.user_by_login(db, login):       # taken a moment ago by another first sign-in
                    raise HTTPException(409, "Two sign-ins at once. Try again.")
                db.run("INSERT INTO users(login, name, avatar_url, auth, token_enc, created, source, provider, ext_id) VALUES (?,?,?,?,?,?,?,?,?)",
                       (login, name or login, picture or None, provider, None, now(), source, provider, ext_id))
            new = u is None
            u = db.one("SELECT * FROM users WHERE provider=? AND ext_id=?", (provider, ext_id))
        welcome({**u, "session_auth": provider})
        u["new"] = new
        return u

    def free_login(name: str) -> bool:
        """Whether a login may be given to a new account: nobody has it, and no deleted account had it (that hash keeps
        a second welcome from its new holder)."""
        return security.user_by_login(db, name) is None and not account.was_deleted(db, s.token_key, name)

    def welcome(user: dict) -> None:
        """The welcome credits, once per account, at its first sign-in (or, for an account from before open sign-up
        that never got them, when it next signs in or starts its first study)."""
        if can_run(user) and not account.was_deleted(db, s.token_key, user["login"]):     # an account made again gets no second welcome
            ledger.grant_signup(user["id"], s.signup_credits)

    def finish_login(request: Request, user: dict) -> str:
        carry = {k: request.session[k] for k in ("pending_seed", "next", "src") if k in request.session}
        sessions.close(request.session.get("sid"))
        request.session.clear()                 # a fresh session at sign-in: nothing set before it carries authority over
        request.session.update(carry)
        request.session["sid"] = sessions.open(user["id"], user["auth"])
        security.audit("sign_in", request, login=user["login"], auth=user["auth"], new=bool(user.get("new")))
        user = {**user, "session_auth": user["auth"]}
        seed = (pending_seeds.pop(request.session.pop("pending_seed", None) or "", None) or (None,))[0]
        if seed and can_run(user):
            try:
                quotas.take(user, "study")
            except security.QuotaExceeded:
                return "/?error=limit"
            return f"/p/{runner.create_project(user, seed)}"
        return security.safe_next(request.session.pop("next", None))

    client_ip = security.client_ip             # the address the server itself saw; never one a client typed into a header

    def wants_json(request: Request) -> bool:
        return request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "")

    @app.exception_handler(StarletteHTTPException)          # also an address no route answers, not only our own refusals
    async def http_error(request: Request, exc: StarletteHTTPException):
        if wants_json(request):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))
        if exc.status_code == 401:
            request.session["next"] = security.safe_next(request.url.path)
            return RedirectResponse("/login", status_code=303)
        message = "There is no page at this address." if exc.status_code == 404 and exc.detail == "Not Found" else exc.detail
        return page(request, "error.html", status=exc.status_code, code=exc.status_code, message=message)

    @app.exception_handler(RequestValidationError)          # ?page_n=abc and the like
    async def bad_value(request: Request, exc: RequestValidationError):
        fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
        message = "The address has a value the site cannot read" + (f" ({', '.join(fields)})." if fields else ".")
        if wants_json(request):                             # the API keeps the status and the detail list its clients know:
            # where, what and which kind. Not the validator's own extras (a link that names its exact version, the
            # value that was sent, internal context)
            detail = [{k: e[k] for k in ("loc", "msg", "type") if k in e} for e in jsonable_encoder(exc.errors())]
            return JSONResponse({"error": message, "detail": detail}, status_code=422)
        return page(request, "error.html", status=400, code=400, message=message)

    @app.exception_handler(Exception)                       # a fault of ours: say so plainly, show nothing of the inside
    async def server_error(request: Request, exc: Exception):
        log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        message = "Something went wrong on our side. It has been logged. Try again in a moment."
        if wants_json(request):
            return JSONResponse({"error": message}, status_code=500)
        return HTMLResponse(PLAIN_PAGE.format(brand=s.brand, title="That did not work", message=message), status_code=500,
                            headers={"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
                                     "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'; object-src 'none'"})

    # ------------------------------------------------------------------ pages
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        """The landing page for a visitor who is not signed in; the prompt page (`/new`) for everyone else, and for an
        address that carries a message for the prompt page (`/?error=...`)."""
        if not current_user(request) and "error" not in request.query_params:
            return page(request, "landing.html")
        return prompt_page(request)

    @app.get("/new", response_class=HTMLResponse)
    def prompt_page(request: Request):
        rows, total = library.list_papers(db, s, limit=3)
        return page(request, "home.html", examples=EXAMPLE_SEEDS, recent=rows, total=total)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(HERE / "static" / "favicon.svg", media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/privacy-policy", response_class=HTMLResponse)
    def privacy_page(request: Request):
        return page(request, "privacy.html", contact=parseaddr(s.mail_from)[1] or "")

    @app.get("/how", response_class=HTMLResponse)
    def how_page(request: Request):
        """What the site is, how a paper is made and reviewed, and how to read the library, for a first visit.
        The numbers of the review rule are the configured ones, so the page cannot drift from the rule."""
        total, accepted, in_review = kept.get("how", lambda: tuple(library.count_papers(db, s, st) for st in ("all", "accepted", "under_review")))
        return page(request, "how.html", criteria=venue.rv.CRITERIA, total=total, accepted=accepted, in_review=in_review,
                    rule={"accept": s.accept_threshold, "revise": s.revise_floor, "criterion": s.criterion_floor,
                          "soundness": max(s.soundness_floor, s.criterion_floor), "rounds": s.max_rounds, "min_reviews": s.min_reviews,
                          "min_pages": s.min_pages, "accept_rule": s.accept_rule}, github_enabled=s.github_enabled)

    @app.get("/q/{code}", include_in_schema=False)
    def qr_redirect(request: Request, code: str):
        """The address inside a printed QR code (and any link that should be counted): the scan is recorded
        (rhweb/track.py) and the visitor goes on to the redeem page (sign in, get the free credits). An unknown shape
        goes on too, uncounted. The phone keeps a random number in a cookie, so that two phones behind one campus
        address count as two. A flyer's number is the same code however many zeros it is written with: 1 is 001."""
        r = RedirectResponse("/redeem", status_code=302, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        if track.CODE.fullmatch(code):
            code = code.zfill(3) if code.isdigit() and code.isascii() else code
            token = request.cookies.get(track.QV_COOKIE, "")
            if not track.QV_TOKEN.fullmatch(token):
                token = secrets.token_urlsafe(18)
                r.set_cookie(track.QV_COOKIE, token, max_age=400 * 86400, path="/q/", secure=secure, httponly=True, samesite="lax")
            tracker.scan(request, code, token)
            request.session["src"] = code
        return r

    @app.get("/redeem", response_class=HTMLResponse)
    def redeem_page(request: Request):
        """Where printed QR codes and every old invitation link land: "Redeem N free credits", the ways to sign in, and
        after the sign-in (which comes back here) the credits in the account. The credits are the welcome grant, given
        once per account whatever is scanned or clicked (rhweb/billing.py: grant_signup)."""
        u = current_user(request)
        if not u:
            request.session["next"] = "/redeem"            # GitHub, Google and the email PIN all come back here
            return page(request, "redeem.html", credits=s.signup_credits, github_enabled=s.github_enabled, web_flow=s.github_web_flow,
                        google_enabled=s.google_enabled, email_enabled=mailer.enabled, hosted=bool(s.hosted_github_owner and s.hosted_github_token))
        welcome(u)                                          # (already given at the sign-in; a no-op then)
        claimed = ledger.welcomed(u["id"])
        return page(request, "redeem.html", credits=s.signup_credits, claimed=claimed)

    # the addresses of the old invitation flow (flyers, mails): they all lead to the redeem page now, none is a 404
    @app.api_route("/access", methods=["GET", "POST"], include_in_schema=False)
    @app.api_route("/access/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
    @app.api_route("/invite", methods=["GET", "POST"], include_in_schema=False)
    @app.api_route("/i/{rest:path}", methods=["GET"], include_in_schema=False)
    def old_invitation(request: Request, rest: str = ""):
        return RedirectResponse("/redeem", status_code=303 if request.method == "POST" else 302,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.get("/healthz")
    async def healthz():                    # nothing is read or computed, and it is answered on the event loop itself:
        return {"ok": True}                 # no database, no worker thread, so it stays quick when the workers are busy

    # ------------------------------------------------------------------ the line (docs/QUEUE.md)
    @app.get("/api/queue")
    def api_queue():
        """How many studies run, how many wait and how long recent ones took. Numbers only: no study, no account."""
        out = runner.queue_stats()
        if rem is not None:
            out["machine"] = "ready" if rem.status()["connected"] else "away"       # is an executor calling in
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    @app.get("/api/queue/{pid}")
    def api_queue_mine(request: Request, pid: str):
        """Where one study stands, for its owner: its place in line, or that it runs, or how it ended."""
        _, p = own_project(request, pid)
        out = {"status": p["status"], "queued_at": p.get("queued_at"), "started_at": p.get("started_at") if p["status"] != "queued" else None}
        if p["status"] == "queued":
            out.update(runner.queue_state(pid) or {"position": None, **runner.queue.snapshot()})
        else:
            out.update(runner.queue.snapshot())
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ the executor's addresses (rhweb/remote.py, docs/EXECUTOR.md)
    # They answer only the holder of the token; to anyone else they do not exist. The executor calls; nothing here calls it.
    JOB_ID = re.compile(r"[0-9a-f]{32}")

    def executor_call(request: Request, jid: str | None = None) -> None:
        if rem is None or not remote_mod.token_ok(s, bearer(request)) or (jid is not None and not JOB_ID.fullmatch(jid)):
            raise HTTPException(404, "Not found.")

    async def executor_body(request: Request) -> dict:
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid JSON.")
        if not isinstance(body, dict) or not str(body.get("executor") or "").strip():
            raise HTTPException(400, "Expected a JSON object that names the executor.")
        return body

    @app.post("/internal/executor/claim", include_in_schema=False)
    async def executor_claim(request: Request):
        executor_call(request)
        body = await executor_body(request)
        kinds = [str(k)[:20] for k in body.get("kinds") or [] if isinstance(k, str)][:20] or None
        try:
            wait = max(0.0, min(25.0, float(body.get("wait") or 0)))
        except (TypeError, ValueError):
            wait = 0.0
        end = time.time() + wait
        while True:                             # held open until there is work: the executor asks again at once
            job = await run_in_threadpool(rem.claim, str(body["executor"]), kinds)
            if job is not None:
                return job
            if time.time() >= end or await request.is_disconnected():
                return Response(status_code=204)
            await asyncio.sleep(0.5)

    @app.get("/internal/executor/jobs/{jid}/folder", include_in_schema=False)
    def executor_folder(request: Request, jid: str, lease: str = ""):
        executor_call(request, jid)
        if not rem.owns(jid, lease) or not rem.in_file(jid).is_file():
            raise HTTPException(410, "Not your job.")
        return FileResponse(rem.in_file(jid), media_type="application/gzip", headers={"Cache-Control": "no-store"})

    @app.post("/internal/executor/jobs/{jid}/beat", include_in_schema=False)
    async def executor_beat(request: Request, jid: str):
        executor_call(request, jid)
        body = await executor_body(request)
        events = body.get("events") if isinstance(body.get("events"), list) else []
        out = await run_in_threadpool(rem.beat, jid, str(body.get("lease") or ""), events)
        if out is None:
            raise HTTPException(410, "Not your job.")
        return out

    @app.put("/internal/executor/jobs/{jid}/folder", include_in_schema=False)
    async def executor_send_folder(request: Request, jid: str, lease: str = ""):
        executor_call(request, jid)
        if not rem.owns(jid, lease):
            raise HTTPException(410, "Not your job.")
        dest, limit, seen = rem.out_file(jid), s.remote_max_mb * 2**20, 0
        part = dest.with_name(dest.name + ".part")
        try:
            with part.open("wb") as f:
                async for chunk in request.stream():
                    seen += len(chunk)
                    if seen > limit:
                        raise HTTPException(413, "That folder is too large.")
                    f.write(chunk)
            if not rem.owns(jid, lease):        # the lease ran out while it was on its way
                raise HTTPException(410, "Not your job.")
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)
        return {"ok": True, "bytes": seen}

    @app.post("/internal/executor/jobs/{jid}/release", include_in_schema=False)
    async def executor_release(request: Request, jid: str):
        executor_call(request, jid)
        body = await executor_body(request)
        if not await run_in_threadpool(rem.release, jid, str(body.get("lease") or "")):
            raise HTTPException(410, "Not your job.")
        return {"ok": True}

    @app.post("/internal/executor/model-status", include_in_schema=False)
    async def executor_model_status(request: Request):
        """Which model login the executor uses and what its fallback keys cost (rhweb/modelstatus.py): kept for the
        admin dashboard. Holds no key; whatever arrives is kept only as plain, bounded data."""
        executor_call(request)
        body = await executor_body(request)
        if not await run_in_threadpool(modelstatus.store, s.data_dir, str(body["executor"]), body.get("status")):
            raise HTTPException(400, "Expected a status object of reasonable size.")
        return {"ok": True}

    @app.post("/internal/executor/jobs/{jid}/done", include_in_schema=False)
    async def executor_done(request: Request, jid: str):
        executor_call(request, jid)
        body = await executor_body(request)
        result = body.get("result") if isinstance(body.get("result"), dict) else {}
        if not await run_in_threadpool(rem.finish, jid, str(body.get("lease") or ""), bool(body.get("ok")), result, str(body.get("error") or "")):
            raise HTTPException(410, "Not your job.")
        return {"ok": True}

    # ------------------------------------------------------------------ field graph (page and public API)
    @app.get("/fields/graph", response_class=HTMLResponse)
    def fields_graph_page(request: Request):
        """The library as a graph of papers: forks, citations and improvements between them, clustered by subfield."""
        return page(request, "graph.html", graph=library.script_json(links.graph(db, s)))

    @app.get("/u/{handle}", response_class=HTMLResponse)
    def profile_page(request: Request, handle: str):
        u = profiles.find(db, s, handle)
        data = profiles.page_data(db, s, u, current_user(request)) if u else None
        if not data:
            raise HTTPException(404, "No such author.")
        return page(request, "profile.html", prof=data)

    @app.get("/me")
    def my_profile(request: Request):
        u = require_user(request)
        return RedirectResponse(f"/u/{profiles.handle(s, u)}", status_code=303)

    @app.get("/api/v1/authors/{handle}", tags=["library"], summary="An author's papers and S-index")
    def api_author(handle: str):
        u = profiles.find(db, s, handle)
        data = profiles.page_data(db, s, u, None) if u else None
        if not data:
            raise HTTPException(404, "No such author.")
        data.pop("consent", None)
        data.pop("own", None)
        return JSONResponse(data, headers={"Access-Control-Allow-Origin": "*"})

    @app.post("/api/account/research-consent")
    async def api_research_consent(request: Request):
        """The account's choice: may the cross-study learner (rhweb/god.py) read the swarm records of its studies?"""
        body = await json_body(request)
        u = require_user(request)
        on = body.get("consent") is True        # a privacy switch: only a real `true` turns it on, never a string or a number
        db.run("UPDATE users SET research_consent=? WHERE id=?", (1 if on else 0, u["id"]))
        security.audit("research_consent", request, consent=on)
        return {"ok": True, "consent": on}

    @app.get("/fields", response_class=HTMLResponse)
    @app.get("/fields/{node_id:path}", response_class=HTMLResponse)
    def fields_page(request: Request, node_id: str = "", offset: int = 0):
        view = ontology.page(node_id, db, s, offset=max(0, offset))
        if not view:
            raise HTTPException(404, "No such field, subfield or topic.")
        return page(request, "fields.html", data=library.script_json(view["detail"]), **view)

    @app.get("/api/v1/ontology", tags=["ontology"], summary="The field graph: domains, fields, subfields and topics, with paper counts")
    def api_ontology(request: Request):
        return kept_body(request, "ontology", lambda: ontology.tree(db, s), headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/api/v1/ontology/{node_id:path}", tags=["ontology"], summary="One node of the field graph: its children and the papers on it or below it")
    def api_ontology_node(request: Request, node_id: str, limit: int = 100, offset: int = 0):
        # the costly part (which paper sits on which node) is kept inside ontology; this slices it
        d = ontology.detail(node_id, db, s, base=base_url(request), limit=max(1, min(limit, 500)), offset=max(0, offset))
        if not d:
            raise HTTPException(404, "No such node in the field graph.")
        return JSONResponse(d, headers={"Access-Control-Allow-Origin": "*"})

    # ------------------------------------------------------------------ sign-in
    @app.get("/login", response_class=HTMLResponse)
    def login(request: Request, error: str = "", next: str = ""):
        if next:
            request.session["next"] = security.safe_next(next)
        u = current_user(request)
        if u and not (error == "github_expired" and github_gone(u)):     # (signed in, but GitHub must be signed in to again)
            return RedirectResponse("/", status_code=303)
        return page(request, "login.html", github_enabled=s.github_enabled, web_flow=s.github_web_flow, dev_login=s.dev_login,
                    google_enabled=s.google_enabled, email_enabled=mailer.enabled, hosted=bool(s.hosted_github_owner and s.hosted_github_token),
                    error=LOGIN_ERRORS.get(error, ""), pending_seed=request.session.get("pending_seed") in pending_seeds)

    @app.get("/logout")
    def logout(request: Request):
        if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):      # another site's link or image must not sign anyone out
            return RedirectResponse("/", status_code=303)
        sessions.close(request.session.get("sid"))             # over on the server too: a copy of the cookie is worth nothing now
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    # ------------------------------------------------------------------ deleting one's own account (rhweb/account.py)
    @app.get("/account/delete", response_class=HTMLResponse)
    def account_delete_page(request: Request, done: int = 0):
        u = current_user(request)
        if not u and done:                      # the page the browser lands on afterwards: signed out, nothing of the account left
            return page(request, "account_delete.html", done=True)
        u = require_user(request)
        return page(request, "account_delete.html", done=False, info=account.summary(db, u["id"]), contact=parseaddr(s.mail_from)[1] or "")

    @app.post("/api/account/delete")
    async def api_account_delete(request: Request):
        """Delete the signed-in account, and only it: the account name typed again, a choice (keep or delete) for each
        of its public papers. Runs still going are stopped first; while they are stopping the answer is 409 with
        `busy`, and the page asks again. Then the outside services, then the rows in one transaction, then the files."""
        body = await json_body(request)
        u = require_user(request)
        if str(body.get("confirm") or "").strip().lower() != u["login"].lower():
            raise HTTPException(400, "Type your account name exactly as shown to confirm.")
        try:
            chosen = account.choices(db, u["id"], body.get("papers"))
        except account.DeleteError as e:
            raise HTTPException(e.code, str(e))
        for p in db.all("SELECT id FROM projects WHERE user_id=? AND status IN ('clarifying','briefing','queued','running')", (u["id"],)):
            runner.cancel(p["id"])              # a queued run leaves the line at once; a running one stops at its next step
        left = account.busy(db, u["id"], set(publishing))
        if left:
            return JSONResponse({"busy": True, "error": "Your account is deleted as soon as this has stopped.", "items": left}, status_code=409)
        token = None
        if u.get("token_enc"):
            try:
                token = fernet.decrypt(u["token_enc"].encode()).decode()
            except InvalidToken:
                token = None

        # each outside step is best effort: a service that does not answer does not keep the account. Payment pages are
        # closed before the rows go (nothing can be paid for the account after); saved cards and the GitHub access
        # are taken away only once the rows are gone, so a deletion that stops at the last check leaves them as they were
        customers = account.stripe_customers(db, u["id"])
        # the repositories the platform kept for an account without GitHub go with it, except one behind a paper that stays public
        hosted = gh_for(u) if u.get("provider") in github.HOSTED_PROVIDERS else None
        hosted_repos = [p["repo_full_name"] for p in db.all("SELECT repo_full_name, paper_id FROM projects WHERE user_id=? AND repo_full_name IS NOT NULL",
                                                            (u["id"],)) if chosen.get(p["paper_id"] or "") != account.KEEP] if hosted else []
        await run_in_threadpool(account.expire_open_checkouts, db, u["id"], stripe.secret_key)
        try:
            done = await run_in_threadpool(account.purge_rows, db, s.token_key, u, chosen, set(publishing))
        except account.DeleteError as e:
            raise HTTPException(e.code, str(e))

        def outside() -> None:
            account.delete_stripe_customers(customers, stripe.secret_key)
            account.revoke_github(s.github_client_id, s.github_client_secret, token)
            for full in hosted_repos:
                try:
                    if not hosted.delete_repo(full):
                        log.warning("account delete: a hosted repository could not be removed (GitHub refused)")
                except Exception as e:
                    log.warning("account delete: a hosted repository could not be removed (%s)", type(e).__name__)
        await run_in_threadpool(outside)
        request.session.clear()                 # its server-side sessions went with the rows: every browser is signed out
        try:
            runner.queue.forget(u["id"])
        except Exception:
            log.exception("account delete: the queue's rows were not removed")
        left_files = await run_in_threadpool(account.purge_files, s, u, done)
        with kept.lock:                         # the library, the feeds and the field graph are built again without the deleted papers
            kept.items.clear()
        security.audit("account_deleted", request, user_id=u["id"], studies=done["studies"], papers_deleted=len(done["deleted_papers"]),
                       papers_kept=len(done["kept_papers"]), files_left=len(left_files))
        return {"ok": True, "studies": done["studies"], "papers_deleted": len(done["deleted_papers"]), "papers_kept": len(done["kept_papers"])}

    @app.get("/auth/github")
    def auth_github(request: Request):
        if not s.github_web_flow:
            raise HTTPException(404, "GitHub web sign-in is not configured.")
        back = f"{oauth_base(request)}/auth/github/callback"      # refused (400) when this address cannot be trusted to be ours
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        return RedirectResponse(github.oauth_authorize_url(s.github_client_id, back, state, s.github_scopes), status_code=303)

    @app.get("/auth/github/callback")
    def auth_github_callback(request: Request, code: str = "", state: str = ""):
        if not s.github_web_flow or not code or not state or not hmac.compare_digest(state.encode(), (request.session.pop("oauth_state", "") or "").encode()):
            return RedirectResponse("/login?error=github", status_code=303)
        try:
            tok = github.oauth_exchange(s.github_client_id, s.github_client_secret, code, f"{oauth_base(request)}/auth/github/callback")
            gu = github.GitHub(tok).user()
        except github.GitHubError:
            return RedirectResponse("/login?error=github", status_code=303)
        user = upsert_user(gu["login"], gu.get("name"), gu.get("avatar_url"), "github", tok, source=request.session.get("src"))
        return RedirectResponse(finish_login(request, user), status_code=303)

    @app.get("/auth/google")
    def auth_google(request: Request):
        if not s.google_enabled:
            raise HTTPException(404, "Google sign-in is not configured.")
        back = f"{oauth_base(request)}/auth/google/callback"      # refused (400) when this address cannot be trusted to be ours
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier, challenge = google.pkce()
        request.session["google_oauth"] = {"state": state, "nonce": nonce, "verifier": verifier}
        return RedirectResponse(google.authorize_url(s.google_client_id, back, state, nonce, challenge), status_code=303)

    @app.get("/auth/google/callback")
    def auth_google_callback(request: Request, code: str = "", state: str = ""):
        held = request.session.pop("google_oauth", None) or {}
        if (not s.google_enabled or not code or not state or not isinstance(held, dict)
                or not hmac.compare_digest(state.encode(), str(held.get("state") or "").encode())):
            return RedirectResponse("/login?error=google", status_code=303)
        try:
            back = f"{oauth_base(request)}/auth/google/callback"
            who = google.claims(google.exchange(s.google_client_id, s.google_client_secret, code, back, str(held.get("verifier") or "")),
                                s.google_client_id, str(held.get("nonce") or ""))
        except google.GoogleError as e:
            security.audit("google_refused", request, why=str(e)[:120])
            return RedirectResponse("/login?error=" + ("google_email" if "email" in str(e) else "google"), status_code=303)
        row = db.one("SELECT login FROM users WHERE provider='google' AND ext_id=?", (who["sub"],))
        login = row["login"] if row else google.google_login(who["email"], lambda name: not free_login(name))
        user = outside_user("google", who["sub"], who["name"] or who["email"].split("@")[0], who["picture"], login, request.session.get("src"))
        return RedirectResponse(finish_login(request, user), status_code=303)

    # ------------------------------------------------------------------ signing in with an email address and a PIN (rhweb/emailpin.py)
    pin_asks = security.Budget(10, 900)                  # PIN mails one address may ask for in 15 minutes
    pin_asks_day = security.Budget(20, 86400)            # and in a day: one caller cannot spend the site's day of PIN mail
    pin_tries = security.Budget(20, 900)                 # and PINs it may type
    PIN_ERRORS = {"wrong": "That PIN is not right. Check the mail and try again.",
                  "expired": "That PIN has run out. Send a new one.",
                  "dead": "Too many wrong tries for that PIN. Send a new one."}

    def email_account(email: str) -> dict | None:
        return db.one("SELECT * FROM users WHERE provider='email' AND ext_id=?", (email,)) if email else None

    @app.get("/auth/email", response_class=HTMLResponse)
    def email_page(request: Request):
        if not mailer.enabled:
            raise HTTPException(404, "Email sign-in is not available here.")
        if current_user(request):
            return RedirectResponse("/", status_code=303)
        return page(request, "email_login.html", resend_s=emailpin.RESEND_S,
                    pending_seed=request.session.get("pending_seed") in pending_seeds)

    @app.post("/auth/email/send")
    async def email_send(request: Request):
        """Mail a PIN to the address typed. Anyone may sign up this way, so every address gets one; the answer never
        says whether an account uses the address."""
        body = await json_body(request)
        if not mailer.enabled:
            raise HTTPException(404, "Email sign-in is not available here.")
        if not pin_asks.allow(client_ip(request)):
            security.audit("email_pin_refused", request, why="address_budget")
            raise HTTPException(429, "Too many PINs asked for from your address. Wait 15 minutes.")
        if not pin_asks_day.allow(client_ip(request)):
            security.audit("email_pin_refused", request, why="address_budget_day")
            raise HTTPException(429, "Too many PINs asked for from your address today. Try again tomorrow, or log in with GitHub or Google.")
        email = emailpin.normal(body.get("email"))
        if not email:
            raise HTTPException(400, "Type your email address.")
        request.session["email_pin"] = {"e": email, "t": int(time.time())}
        # the waits and the hour's limit are the address's own (rhweb/emailpin.py: issue)
        pin, wait = await run_in_threadpool(emailpin.issue, db, s.token_key, email)
        if pin is None:
            # the wait comes from the address's own sends, counted alike for every address (rhweb/emailpin.py: issue)
            if wait <= emailpin.RESEND_S:
                error = f"A PIN was sent a moment ago. You can ask for a new one in {wait} seconds."
            elif wait <= 3600:
                error = f"Too many PINs for this address this hour. Try again in {-(-wait // 60)} minutes."
            else:
                error = "Too many PINs for this address today. Try again tomorrow."
            return JSONResponse({"error": error, "wait": wait}, status_code=429)
        # every address may sign up, so there is nothing for the answer's time to give away: the mail is sent now, and a
        # mail that does not go out (the day's PIN budget spent, the provider refusing) is said, not hidden
        try:
            sent = await run_in_threadpool(mailer.send, email, *emailpin.mail(s.brand, pin, base_url(request)), pin=True)
        except Exception as e:              # (the mailer catches what a provider raises; anything else is logged)
            log.warning("email PIN: the mail was not sent (%s)", type(e).__name__)
            sent = False
        if not sent:
            await run_in_threadpool(emailpin.withdraw, db, s.token_key, email)
            security.audit("email_pin_not_sent", request)
            return JSONResponse({"error": "We could not send the email just now. Try again in a few minutes, or log in with GitHub or Google."},
                                status_code=503)
        security.audit("email_pin_sent", request)
        return {"ok": True, "to": emailpin.masked(email), "resend_in": emailpin.RESEND_S}

    @app.post("/auth/email/verify")
    async def email_verify(request: Request):
        body = await json_body(request)
        held = request.session.get("email_pin")
        email = emailpin.normal(held.get("e")) if isinstance(held, dict) else ""
        if not email or not mailer.enabled:
            raise HTTPException(400, "Ask for a PIN first.")
        if not pin_tries.allow(client_ip(request)):
            security.audit("email_pin_refused", request, why="tries_budget")
            raise HTTPException(429, "Too many tries from your address. Wait 15 minutes.")
        what = await run_in_threadpool(emailpin.check, db, s.token_key, email, str(body.get("pin") or ""))
        if what != "ok":
            security.audit("email_pin_wrong", request, why=what)
            return JSONResponse({"error": PIN_ERRORS[what], "resend": what != "wrong"}, status_code=400)
        known = email_account(email)
        login = known["login"] if known else emailpin.email_login(email, lambda name: not free_login(name))
        request.session.pop("email_pin", None)
        user = outside_user("email", email, email.split("@")[0], "", login, request.session.get("src"))
        return {"ok": True, "next": finish_login(request, user)}

    @app.post("/auth/device/start")
    async def device_start(request: Request):
        await json_body(request)
        if not s.github_enabled:
            raise HTTPException(404, "GitHub sign-in is not configured.")
        try:
            d = github.device_start(s.github_client_id, s.github_scopes)
        except github.GitHubError as e:
            raise HTTPException(502, str(e))
        request.session["device_code"] = d["device_code"]
        return {"user_code": d["user_code"], "verification_uri": d["verification_uri"], "interval": d.get("interval", 5),
                "expires_in": d.get("expires_in", 900)}

    @app.post("/auth/device/poll")
    async def device_poll(request: Request):
        await json_body(request)
        code = request.session.get("device_code")
        if not code or not s.github_enabled:
            raise HTTPException(400, "Start the sign-in again.")
        r = await run_in_threadpool(github.device_poll, s.github_client_id, code)
        if r.get("access_token"):
            request.session.pop("device_code", None)
            try:
                gu = await run_in_threadpool(lambda: github.GitHub(r["access_token"]).user())
            except github.GitHubError as e:
                raise HTTPException(502, str(e))
            user = upsert_user(gu["login"], gu.get("name"), gu.get("avatar_url"), "github", github.oauth_token(r), source=request.session.get("src"))
            return {"status": "ok", "next": finish_login(request, user)}
        if r.get("error") in ("authorization_pending", "slow_down"):
            return {"status": "pending", "slow_down": r.get("error") == "slow_down"}
        request.session.pop("device_code", None)
        return {"status": "failed", "error": r.get("error_description") or r.get("error") or "sign-in failed"}

    @app.post("/auth/dev")
    async def auth_dev(request: Request):
        check_origin(request)
        if not s.dev_login:
            raise HTTPException(404, "Not available.")
        form = await request.form()
        # Two counts of wrong codes, both checked before the code is looked at (no `await` between the check and the
        # count, so requests cannot slip in between): per address, and for the whole site. The second one holds even
        # if every guess arrives from a new address: the code then gets a fixed number of guesses a day, from anyone.
        ip, t = client_ip(request), time.time()
        locked = security.code_locked(db, ip, t)
        if locked:
            if locked.startswith("address") or code_lock_log.allow("site"):       # the site-wide lock: one line a minute, not one per guess
                security.audit("access_code_locked" if locked.startswith("address") else "access_code_locked_for_everyone", request)
            return RedirectResponse("/login?error=attempts" + ("_day" if locked.endswith("_day") else ""), status_code=303)
        if not hmac.compare_digest(str(form.get("code", "")).strip().lower().encode(), s.dev_code.lower().encode()):
            security.code_wrong(db, ip, t)
            security.audit("access_code_wrong", request)
            return RedirectResponse("/login?error=code", status_code=303)
        ident = dev_identity
        if ident is None:  # act as the GitHub account logged in on this machine
            def host_account():
                tok = github.gh_cli_token()
                try:
                    return github.GitHub(tok).user() if tok else None
                except github.GitHubError:
                    return None
            gu = await run_in_threadpool(host_account)
            if not gu:                          # no shared stand-in name: "dev" is a name anyone can hold at GitHub
                security.audit("login_refused", request, reason="no_host_identity")
                return RedirectResponse("/login?error=github", status_code=303)
            ident = {"login": gu["login"], "name": gu.get("name"), "avatar_url": gu.get("avatar_url")}
        user = upsert_user(ident["login"], ident.get("name"), ident.get("avatar_url"), "dev")
        return RedirectResponse(finish_login(request, user), status_code=303)

    # ------------------------------------------------------------------ projects
    def keep_seed(request: Request, seed: str) -> None:
        """The seed waits on the server until the sign-in; the cookie only carries its ticket."""
        token, now_t = secrets.token_urlsafe(12), time.time()
        for k in [k for k, (_, t) in pending_seeds.items() if now_t - t > 3600] + list(pending_seeds)[:max(0, len(pending_seeds) - 500)]:
            pending_seeds.pop(k, None)
        pending_seeds[token] = (seed, now_t)
        request.session["pending_seed"] = token

    @app.post("/start")
    async def start_from_form(request: Request):
        """The home page prompt box (works without JavaScript)."""
        check_origin(request)
        seed = str((await request.form()).get("seed", "")).strip()
        if len(seed) < 12:
            return RedirectResponse("/?error=short", status_code=303)
        seed = seed[:MAX_SEED]
        u = current_user(request)
        if not u:
            keep_seed(request, seed)
            tracker.prompt(request, seed, request.session.get("src"))
            return RedirectResponse("/login", status_code=303)
        if not can_run(u):
            return RedirectResponse("/?error=access", status_code=303)
        if await run_in_threadpool(github_lapsed, u):      # before the study exists: sign in again, then it starts by itself
            expire_github(request, u, "/")
            keep_seed(request, seed)
            return RedirectResponse(GITHUB_RELOGIN, status_code=303)
        try:
            quotas.take(u, "study")
        except security.QuotaExceeded as e:
            security.audit("quota", request, login=u["login"], kind=e.kind, limit=e.limit)
            return RedirectResponse("/?error=limit", status_code=303)
        return RedirectResponse(f"/p/{runner.create_project(u, seed)}", status_code=303)

    @app.post("/api/projects")
    async def api_create_project(request: Request):
        body = await json_body(request)
        u = require_user(request)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        seed = str(body.get("seed", "")).strip()
        if len(seed) < 12:
            raise HTTPException(400, "Describe the research idea in a sentence or two.")
        if await run_in_threadpool(github_lapsed, u):
            return relogin(request, u, "/")
        spend(request, u, "study")
        welcome(u)                                  # an account invited since it last signed in has its welcome credits now
        try:
            pid = runner.create_project(u, seed[:MAX_SEED])
        except Exception:
            quotas.give_back(u, "study")            # nothing was started
            raise
        return {"id": pid}

    @app.post("/api/papers/{paper_id}/fork")
    async def api_fork(request: Request, paper_id: str):
        """Fork a paper: a new study of the signed-in person's that starts from this paper (its code and runs are in
        the address in the new study's seed), with their direction as the seed. It is a study like any other: questions,
        brief, approval. Once published, the new paper is linked to this one as its fork."""
        body = await json_body(request)
        u = require_user(request)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        parent = paper_or_404(paper_id)
        direction = " ".join(str(body.get("direction", "")).split())
        if len(direction) < 12:
            raise HTTPException(400, "Say in a sentence or two what your fork should change or test.")
        if await run_in_threadpool(github_lapsed, u):
            return relogin(request, u, f"/papers/{paper_id}")
        spend(request, u, "study")
        welcome(u)
        seed = (f"{direction[:3000]}\n\nThis study is a fork of the {s.brand} paper \"{parent['title'][:300]}\" ({parent['id']}, "
                f"{base_url(request)}/papers/{parent['id']}). Start from its code and recorded runs (download "
                f"{base_url(request)}/papers/{parent['id']}/source.tar.gz), reproduce its main result first, and cite it by its id.")
        try:
            pid = runner.create_project(u, seed[:MAX_SEED])
        except Exception:
            quotas.give_back(u, "study")
            raise
        db.update_project(pid, forked_from=parent["id"])
        return {"id": pid, "url": f"/p/{pid}"}

    @app.get("/projects", response_class=HTMLResponse)
    def projects_page(request: Request):
        u = require_user(request)
        rows = db.all("SELECT id, seed, title, status, phase, created, paper_id, repo_url FROM projects WHERE user_id=? ORDER BY created DESC", (u["id"],))
        return page(request, "projects.html", projects=rows)

    @app.get("/p/{pid}", response_class=HTMLResponse)
    def project_page(request: Request, pid: str):
        u, p = own_project(request, pid)
        # the Exploration tab: where the site offers exploring levels, or for a study that has a swarm record already
        explore_on = swarm_view.enabled(s) or bool(db.one("SELECT 1 FROM swarm_items WHERE project_id=? LIMIT 1", (p["id"],)))
        return page(request, "project.html", p=p, stations=[(k, STATION_LABELS[k]) for k in STATIONS], explore_on=explore_on,
                    explore_level=swarm_view.level_of(p))

    def project_state(u: dict, p: dict, after: int) -> dict:
        idx = STATIONS.index(p["phase"]) if p["phase"] in STATIONS else 0
        stations = []
        for i, k in enumerate(STATIONS):
            if p["status"] == "done" or p["paper_id"]:
                st = "done" if (k != "publish" or p["paper_id"]) else "active"
            elif i < idx:
                st = "done"
            elif i == idx:
                st = "failed" if p["status"] in ("failed", "cancelled") else "active"
            else:
                st = "pending"
            stations.append({"id": k, "label": STATION_LABELS[k], "state": st})
        out = {"id": p["id"], "status": p["status"], "phase": p["phase"], "seed": p["seed"], "title": p["title"],
               "questions": p["questions"], "answers": p["answers"], "brief": p["brief"], "repo_url": security.http_url(p["repo_url"]) or None,
               "error": p["error"], "paper_id": p["paper_id"], "paper_listed": bool(p["paper_id"]) and bool(library.get_paper(db, s, p["paper_id"])),
               "stations": stations, "balance": ledger.balance(u["id"]),
               "est_credits": p["est_credits"], "charged_credits": p["charged_credits"],
               "events": db.events(p["id"], after)}
        if p["status"] == "queued":
            out["queue"] = runner.queue_state(p["id"])     # {"position", "waiting", "running", "capacity"}
        if p["brief"]:
            # at the exploration level the owner chose: the breakdown on the page adds up to the number they confirm
            out["estimate"] = est = swarm_view.estimate_for(p["brief"], swarm_view.level_of(p))
            # why a start would be refused for lack of credits or of an open study class, in the words the start itself would use
            bal, gpu = ledger.balances(u["id"]), est["study_class"] == "gpu"
            out["balances"] = bal
            closed = class_closed(u, p)
            if p["status"] not in ("awaiting_approval", "failed", "cancelled"):
                pass                                # nothing to start: a run in progress has its hold already
            elif closed:
                out["start_blocked"] = {"reason": "gpu_closed" if closed.cls == "gpu" else "class_closed", "message": str(closed)}
            elif (bal["paid"] if gpu else bal["total"]) < (p["est_credits"] or 0):
                have = bal["paid"] if gpu else bal["total"]
                out["start_blocked"] = {"reason": "credits", "needed": p["est_credits"] or 0, "balance": have,
                                        "message": billing.InsufficientCredits(have, p["est_credits"] or 0, gpu).message()}
            # what the owner confirms before anything is held: this estimate, in credits (`start` takes it back)
            out["confirm"] = {"credits": int(p["est_credits"] or 0), "note": billing.HOLD_NOTE, "usage": billing.USAGE_NOTE}
            out["explore"] = explore_choice(u, p)
        elif p["status"] == "awaiting_answers":
            # an account that cannot pay the smallest study is told before it types its answers
            need, have = billing.estimate("quick", "cpu", 30)["total"], out["balance"]
            if have < need:
                out["start_blocked"] = {"reason": "credits", "needed": need, "balance": have,
                                        "message": f"A study needs at least {need} credits and you have {have}."}
        if github_gone(u) and p["status"] in ("awaiting_answers", "awaiting_approval", "failed", "cancelled") and not p["paper_id"]:
            out["start_blocked"] = {"reason": "github_login", "message": GITHUB_EXPIRED,
                                    "login": f"{GITHUB_RELOGIN}&next=/p/{p['id']}"}
        # what the page offers next to a refusal for lack of credits: the packs, and this one study's cost by card
        out["pay"] = study_pay(u, p) if (out.get("start_blocked") or {}).get("reason") == "credits" or (p["paper_id"] and p["brief"]) else None
        paper = venue.get(db, p["paper_id"]) if p["paper_id"] else None
        if paper:
            out["review"] = review_state(p, paper)
        if p["checks"]:
            c = p["checks"]
            out["checks"] = {k: c.get(k) for k in ("passed", "pdf", "pages", "runs_ok", "runs_failed", "systems", "seeds", "reasons",
                                                   "unsupported_numbers", "compute_seconds")}
            out["checks"]["run_summary"] = blind.scrub_prose(c.get("agent_summary") or "") or None
            integ = c.get("integrity") or {}         # the number check, summarised for the study page
            out["checks"]["integrity"] = {"ok": integ.get("ok"), "traced": integ.get("traced"), "untraced": len(integ.get("untraced") or []),
                                          "reexecuted": len({r.get("run_id") for r in integ.get("reexecuted") or []}),
                                          "reexecution_ok": all(r.get("match") is True for r in integ.get("reexecuted") or []
                                                                if not r.get("skipped"))} if integ else None
            out["checks"]["citations"] = {k: (c.get("citations") or {}).get(k) for k in ("cited", "cited_verified", "ok")}
            out["checks"]["ready"] = (c.get("rh_check") or {}).get("ready")
            out["checks"]["warnings"] = (c.get("rh_check") or {}).get("warns", [])[:8]
        ws = Path(p["workspace"]) if p["workspace"] else None
        if ws and ws.exists():
            # the workspace is written by model-made code: only real files inside it are read or listed, never a link out of it
            out["has_pdf"] = bool(security.inside(ws, ws / "paper" / "main.pdf"))
            table = security.inside(ws, ws / "results" / "tables" / "main.md")
            out["table_md"] = table.read_text(errors="replace")[:6000] if table else None
            figs = ws / "results" / "figures"
            out["figures"] = sorted(f.name for f in figs.glob("*.png") if security.inside(ws, f))[:8] if security.inside_dir(ws, figs) else []
        return out

    def review_state(p: dict, paper: dict) -> dict:
        """Where the study's paper stands at the venue, for the study page: status, the latest decision and a
        short view of each review (the full record is the public page), and whether the owner must act."""
        d = library.latest_decision(paper) or {}
        this = next((r for r in venue.rounds(db, paper) if r["round"] == d.get("round")), None) or {}
        waiting = paper["status"] in library.WAITING and p["status"] not in ("queued", "running")
        idle = paper["status"] == "submitted" and not library.pending(paper)
        return {"status": paper["status"], "label": library.status_label(paper), "round": paper["round"] or 1, "version": paper["version"],
                "score": paper["score"], "in_progress": library.pending(paper), "max_rounds": s.max_rounds,
                "waiting_for_direction": waiting, "can_start_review": idle,
                "error": p["error"] if (idle or waiting) else None,
                "decision": {k: d.get(k) for k in ("round", "decision", "rule_decision", "chair_recommendation", "mean_overall",
                                                   "criterion_means", "thresholds", "reasons", "n_reviews", "final")} if d else None,
                "reviews": [{"slot": r.get("slot") or i, "overall": r["overall"], "recommendation": r["recommendation"],
                             "number_check": r["number_check"]["status"],
                             "reproduction": (r.get("reproduction") or {}).get("status"), "required_changes": r["required_changes"][:8]}
                            for i, r in enumerate(this.get("reviews") or [], 1)],
                "meta_review": {"recommendation": this["meta_review"]["recommendation"],
                                "text": this["meta_review"]["text"][:4000]} if this.get("meta_review") else None,
                "direction_limits": {"min": venue.DIRECTION_MIN, "max": venue.DIRECTION_MAX}}

    def class_closed(u: dict, p: dict):
        """The refusal a start of this study would meet for its class (compute.ClassUnavailable), or None."""
        b = p["brief"] or {}
        cls = "gpu" if billing.study_class(b.get("hardware")) == "gpu" else (b.get("compute") if b.get("compute") in compute.CLASSES else "cpu-mac")
        try:
            compute.check(s, billing.plan_of(db, u["id"]), cls, b.get("compute_needs"))
        except compute.ClassUnavailable as e:
            return e
        return None

    def explore_choice(u: dict, p: dict) -> dict | None:
        """How widely the study may explore (rhweb/swarm.py: LEVELS), each level with its estimate and whether this
        account may choose it now. None where only the single pass is offered (RH_SWARM off): the page shows nothing new."""
        if not swarm_view.enabled(s):
            return None
        why = swarm_view.levels_for(db, s, u, billing.plan_of(db, u["id"]), p["id"])
        level = swarm_view.level_of(p)
        return {"level": level, "halted": swarm_view.halted(db),
                "levels": [{"key": k, "label": lv["label"], "what": lv["what"], "swarm": lv["swarm"],
                            "credits": swarm_view.estimate_for(p["brief"], k)["total"], "available": why[k] is None,
                            "reason": why[k]} for k, lv in swarm_view.LEVELS.items()]}

    def study_cost(p: dict) -> int:
        """What a run of this study holds: its brief's estimate, or the smallest study's before there is a brief."""
        return int(p["est_credits"] or 0) if p["brief"] else billing.estimate("quick", "cpu", 30)["total"]

    def study_pay(u: dict, p: dict) -> dict | None:
        """This study's cost as a card payment (billing.study_payment), where card payments are on for the account."""
        if not (stripe.inpage and can_run(u)):
            return None
        pay = billing.study_payment(study_cost(p))
        return {k: pay[k] for k in ("credits", "usd", "cost", "extra")} if pay else None

    @app.get("/api/projects/{pid}")
    def api_project(request: Request, pid: str, after: int = 0):
        with db.connection_scope():
            u, p = own_project(request, pid)
            return project_state(u, p, max(0, min(after, 2**62)))

    @app.get("/api/projects/{pid}/swarm")
    def api_swarm(request: Request, pid: str):
        """The study's research swarm as it runs (rhweb/swarm.py): its agents, every node, the directions given."""
        with db.connection_scope():
            u, p = own_project(request, pid)
            out = swarm_view.state(db, pid)
            frozen = bool((out.get("meta") or {}).get("frozen"))
            out["can_steer"] = p["status"] in ("queued", "running") and can_run(u) and not frozen
            out["media"] = study_media(p)
            return out

    @app.post("/api/projects/{pid}/swarm/steer")
    async def api_swarm_steer(request: Request, pid: str):
        """The owner points at a node: follow (more agents there), adjust (change its idea), avoid (park its agent).
        The run takes it before its next round."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        if not can_run(u):
            raise HTTPException(403, "This account cannot direct studies.")
        if p["status"] not in ("queued", "running"):
            raise HTTPException(409, "The swarm takes directions while the study is running.")
        if ((swarm_view.state(db, pid).get("meta") or {}).get("frozen")):
            raise HTTPException(409, "The swarm has finished: the study is running its main experiments with the best result now.")
        if len(db.all("SELECT 1 FROM swarm_steer WHERE project_id=? AND taken IS NULL", (pid,))) >= 10:
            raise HTTPException(429, "Ten directions are waiting already. Give the swarm a moment to take them.")
        given = db.all("SELECT created FROM swarm_steer WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, swarm_view.STEER_PER_STUDY))
        if len(given) >= swarm_view.STEER_PER_STUDY:
            raise HTTPException(429, f"This study has had {swarm_view.STEER_PER_STUDY} directions, the most one study takes.")
        if given and given[0]["created"] >= time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - swarm_view.STEER_GAP_S)):
            raise HTTPException(429, f"One direction every {swarm_view.STEER_GAP_S} seconds, please.")
        try:
            sid = swarm_view.add_steer(db, pid, str(body.get("node") or ""), str(body.get("action") or "follow"),
                                       str(body.get("text") or ""), u["id"])
        except ValueError as e:
            raise HTTPException(400, str(e))
        db.event(pid, "log", f"You gave a direction on {str(body.get('node'))[:12]} ({body.get('action') or 'follow'}); the swarm "
                             "takes it before its next round", "experiments")
        return {"ok": True, "id": sid}

    def study_media(p: dict) -> list[dict]:
        """What the study has made to look at so far (results/media/manifest.json, results/figures/*.png), for the live
        panels. Only real files inside the workspace are listed."""
        ws = Path(p["workspace"]) if p["workspace"] else None
        if not ws or not ws.exists():
            return []
        return media.listing(ws, f"/p/{p['id']}/media/")

    @app.get("/p/{pid}/media/{name}")
    def study_media_file(request: Request, pid: str, name: str):
        _, p = own_project(request, pid)
        ws = Path(p["workspace"]) if p["workspace"] else None
        f = media.find(ws, name) if ws else None
        if not f:
            raise HTTPException(404, "No such file.")
        return media.response(f)

    @app.post("/api/projects/{pid}/answers")
    async def api_answers(request: Request, pid: str):
        body = await json_body(request)
        u, p = own_project(request, pid)
        if p["status"] != "awaiting_answers":
            raise HTTPException(409, "This project is not waiting for answers.")
        raw = body.get("answers") if isinstance(body.get("answers"), dict) else {}
        ids = {q["id"] for q in (p["questions"] or {}).get("questions", [])} | {"notes"}
        answers = {k: str(v).strip()[:1500] for k, v in raw.items() if k in ids and str(v).strip()}
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        # the brief and its real estimate are written now; nothing is held and nothing joins the line until the owner
        # confirms that estimate (`/start`). An account short of it is shown the estimate and the ways to pay for it
        # (and was told the smallest study's cost above the questions: `start_blocked`)
        if not runner.submit_answers(pid, answers):
            raise HTTPException(409, "This project is not waiting for answers.")
        return {"ok": True}

    @app.post("/api/projects/{pid}/brief/revise")
    async def api_revise_brief(request: Request, pid: str):
        """Before the run is approved the owner can ask for changes to the setup; the brief is rewritten with them."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        if p["status"] != "awaiting_approval":
            raise HTTPException(409, "The brief can only be changed while it is waiting for your approval.")
        note = str(body.get("note", "")).strip()
        if len(note) < 5:
            raise HTTPException(400, "Say what should change.")
        spend(request, u, "chat")                   # the brief is rewritten by a model: it counts like a question to the assistant
        runner.revise_brief(pid, note[:1500])
        return {"ok": True}

    @app.get("/api/projects/{pid}/chat")
    def api_chat_history(request: Request, pid: str):
        own_project(request, pid)
        return {"messages": db.messages(pid)}

    @app.post("/api/projects/{pid}/chat")
    async def api_chat(request: Request, pid: str):
        """Ask the assistant about this study. It can read the study, not change it."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        if not can_run(u):
            raise HTTPException(403, "The assistant is available to accounts that can run studies.")
        message = str(body.get("message", "")).strip()
        if not message:
            raise HTTPException(400, "Type a question.")
        with chat_lock:
            if pid in chatting:
                raise HTTPException(409, "The assistant is still answering your last question.")
            chatting.add(pid)
        try:
            spend(request, u, "chat")               # counted only once the question is really going to be asked
            history = db.messages(pid, limit=24)
            db.add_message(pid, "user", message[:2000])
            info = {"status": p["status"], "title": p["title"], "seed": p["seed"]}
            ws = Path(p["workspace"]) if p["workspace"] else None
            try:
                reply = await run_in_threadpool(backend.chat, ws, info, history, message[:2000])
            except Exception as e:                       # the question stays in the record; the failure is said plainly
                log.warning("assistant failed on study %s: %s", pid, str(e)[:500])      # the detail is for the log, not the page
                reply = "The assistant could not answer just now. Try again in a moment."
            db.add_message(pid, "assistant", reply)
        finally:
            with chat_lock:
                chatting.discard(pid)
        return {"ok": True, "messages": db.messages(pid)}

    @app.post("/api/projects/{pid}/explore")
    async def api_explore(request: Request, pid: str):
        """The owner chooses how widely the study explores before starting it: the estimate is made again for that
        level, and the page shows it to be confirmed (nothing is held here)."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        if p["status"] not in ("awaiting_approval", "failed", "cancelled") or not p["brief"] or p["paper_id"]:
            raise HTTPException(409, "The exploration level is chosen before the study starts.")
        level = str(body.get("level") or "")
        if level not in swarm_view.LEVELS:
            raise HTTPException(400, "Choose single, focused, balanced or wide.")
        if level != "single":
            why = swarm_view.levels_for(db, s, u, billing.plan_of(db, u["id"]), pid).get(level)
            if why:
                raise HTTPException(409, f"{swarm_view.LEVELS[level]['label']} is not available: {why}.")
        est = swarm_view.estimate_for(p["brief"], level)
        db.update_project(pid, explore=level, est_credits=est["total"])
        return {"ok": True, "level": level, "credits": est["total"]}

    @app.post("/api/projects/{pid}/start")
    async def api_start(request: Request, pid: str):
        """The owner confirmed the estimated cost (`confirm_credits`, the number they were shown): hold it and queue the run."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        if p["status"] not in ("awaiting_approval", "failed", "cancelled") or not p["brief"] or p["paper_id"]:
            raise HTTPException(409, "This project cannot be started now.")     # a submitted study changes only through a revision
        try:                                        # nothing is held unless the owner confirmed this estimate, as it stands
            billing.confirm(p["est_credits"], body.get("confirm_credits"))
        except billing.NotConfirmed as e:
            raise HTTPException(409, str(e))
        if await run_in_threadpool(github_lapsed, u):      # the run would make (or push to) the repository with this token
            return relogin(request, u, f"/p/{pid}")
        try:
            quotas.room(u)                          # as many at work as one account may have: this one waits its turn
        except security.QuotaExceeded as e:
            raise HTTPException(429, str(e))
        level = swarm_view.level_of(p)
        if level != "single":                       # the switch, the daily limit and the places, again at the moment of the start
            why = (swarm_view.levels_for(db, s, u, billing.plan_of(db, u["id"]), pid).get(level)
                   if swarm_view.enabled(s) else "not offered on this site")
            if why:
                raise HTTPException(409, f"{swarm_view.LEVELS[level]['label']} is not available just now: {why}. "
                                         "Choose another level (Single pass always works).")
        # every start counts, the first one and each restart of a failed or stopped run: a study is not a ticket to
        # an unlimited number of runs (each one sets the author agent to work)
        spend(request, u, "start")
        try:
            runner.start(pid, body.get("confirm_credits"))
        except billing.NotConfirmed as e:
            quotas.give_back(u, "start")            # the estimate changed meanwhile: nothing was held
            raise HTTPException(409, str(e))
        except QueueFull as e:
            quotas.give_back(u, "start")            # nothing was started
            raise HTTPException(503, str(e))
        except billing.InsufficientCredits as e:
            quotas.give_back(u, "start")            # nothing was started
            raise HTTPException(402, e.message("This run"))
        except compute.ClassUnavailable as e:
            quotas.give_back(u, "start")            # nothing was started, nothing held
            raise HTTPException(409, str(e))
        except Exception:
            quotas.give_back(u, "start")
            raise
        swarm_view.note_start(db, u["id"], pid, level)
        return {"ok": True}

    def study_charge(u: dict, p: dict) -> dict:
        """What paying for this study by card comes to (billing.study_payment), or HTTPException when it cannot be paid for:
        it is not waiting to be started, it is a GPU study (no payment opens one), or the account has the credits already."""
        waiting = p["status"] == "awaiting_answers" or (p["brief"] and (p["status"] in ("awaiting_approval", "failed", "cancelled") or p["paper_id"]))
        if not waiting or p["status"] in ("queued", "running"):
            raise HTTPException(409, "This study is not waiting to be started.")
        gpu = bool(p["brief"]) and billing.study_class(p["brief"].get("hardware")) == "gpu"
        closed = class_closed(u, p) if p["brief"] else None
        if closed:
            raise HTTPException(409, str(closed))   # no payment opens a GPU study, or one that needs a machine there is none of
        cost, bal = study_cost(p), ledger.balances(u["id"])
        if (bal["paid"] if gpu else bal["total"]) >= cost:
            raise HTTPException(409, "You have enough credits for this study. Nothing was charged.")
        pay = billing.study_payment(cost)
        item = billing._item(billing.STUDY, pay["credits"]) if pay else None
        if not item:
            raise HTTPException(409, "This study cannot be paid for by card.")
        return item

    @app.post("/api/projects/{pid}/cancel")
    async def api_cancel(request: Request, pid: str):
        await json_body(request)
        own_project(request, pid)
        runner.cancel(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/publish")
    async def api_publish(request: Request, pid: str):
        """Submit the finished study to the venue: the publish gate, then the paper is public with status
        `submitted` and its first review round starts in the background."""
        body = await json_body(request)
        u, _ = own_project(request, pid)
        if not can_run(u):                      # submitting starts a review round: the same rule as every other run
            raise HTTPException(403, "This account cannot start studies.")

        def publish() -> dict:                  # citation lookups, pdftotext, git archive: off the event loop
            with publish_lock:                  # one publication per study, even on a double click
                p = db.project(pid)
                if p["paper_id"]:
                    return {"ok": True, "paper_id": p["paper_id"]}
                if p["status"] != "done" or not p["workspace"]:
                    raise HTTPException(409, "Only a finished study that passed its checks can be published.")
                try:
                    paper = library.publish_workspace(db, s, Path(p["workspace"]), user=u, project=p, repo_url=p["repo_url"],
                                                      field=p["field"] or "", subfield=p["subfield"] or "", backend_name=p["backend"],
                                                      model=backend.model, resolver=resolver, seed=p["seed"],
                                                      # an executor builds the paper and runs the code again; this server does neither
                                                      checks=platform_checks(backend, Path(p["workspace"]), resolver, s.min_pages)
                                                      if rem is not None else None)
                except library.PublishError as e:
                    raise HTTPException(422, str(e))
                db.update_project(pid, paper_id=paper["id"])
                try:
                    runner.start_review(paper["id"])        # round 1, in the background
                except venue.VenueError as e:
                    db.event(pid, "error", f"the review round could not be started: {str(e)[:300]}", "publish")
            pushed = True
            # the published commit must exist in the study repository, and nothing that was put there from outside
            pushed = mirror.mirror_project(db, s, pid, Path(p["workspace"]), gh_for(u) if p["repo_full_name"] else None,
                                           f"https://github.com/{p['repo_full_name']}.git" if p["repo_full_name"] else None)
            made_public, repo_note = False, ""
            if body.get("make_repo_public") and p["repo_full_name"] and not pushed:
                repo_note = "The repository was left private: the last push to it failed, so what it holds could not be confirmed."
                db.event(pid, "log", repo_note, "publish")
            elif body.get("make_repo_public") and p["repo_full_name"] and transcript_in_history(Path(p["workspace"])):
                repo_note = ("The repository was left private: its history contains a raw working transcript written by an older "
                             "version of the platform. Remove it from the history before making the repository public.")
                db.event(pid, "log", repo_note, "publish")
            elif body.get("make_repo_public") and p["repo_full_name"]:
                gh = gh_for(u)
                try:
                    if gh:
                        gh.set_private(p["repo_full_name"], False)
                        made_public = True
                except github.GitHubError as e:
                    db.event(pid, "log", f"could not make the repository public: {str(e)[:200]}", "publish")
            db.update_project(pid, repo_private=0 if made_public else 1)
            db.event(pid, "phase", f"Submitted to the venue as {paper['id']}; the paper and its reviews are public", "publish")
            return {"ok": True, "paper_id": paper["id"], "repo_public": made_public, "repo_note": repo_note,
                    "listed": library.is_listed(paper, s), "status": "submitted"}

        with chat_lock:                         # a second click, or forty scripted ones, do not each hold a worker for the whole check
            if pid in publishing:
                raise HTTPException(409, "This study is being submitted right now. Give it a moment.")
            publishing.add(pid)
        try:
            return await run_in_threadpool(publish)
        finally:
            with chat_lock:
                publishing.discard(pid)

    def owned_paper(p: dict) -> dict:
        paper = venue.get(db, p["paper_id"]) if p["paper_id"] else None
        if not paper:
            raise HTTPException(409, "This study has not been submitted.")
        return paper

    @app.post("/api/projects/{pid}/direction")
    async def api_direction(request: Request, pid: str):
        """The owner's direction for the revision, after a round that did not accept the paper. The text is
        what a person typed: the server stores it as written, publishes it under their name as the author's own
        direction, and the revision carries it out and does nothing else. There is no default and no generated direction."""
        body = await json_body(request)
        u, p = own_project(request, pid)
        owned_paper(p)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        if await run_in_threadpool(github_lapsed, u):      # the revision pushes to the study's repository with this token
            return relogin(request, u, f"/p/{pid}")
        spend(request, u, "revision")              # (the revision holds the estimate only once the owner confirmed it: start_revision)
        try:
            await run_in_threadpool(runner.start_revision, pid, u, body.get("direction"), body.get("confirm_credits"))
        except billing.NotConfirmed as e:
            quotas.give_back(u, "revision")
            raise HTTPException(409, str(e))
        except venue.VenueError as e:
            quotas.give_back(u, "revision")         # nothing was started
            raise HTTPException(e.code, str(e))
        except QueueFull as e:
            quotas.give_back(u, "revision")
            raise HTTPException(503, str(e))
        except billing.InsufficientCredits as e:
            quotas.give_back(u, "revision")
            raise HTTPException(402, e.message("The revision"))
        except compute.ClassUnavailable as e:
            quotas.give_back(u, "revision")
            raise HTTPException(409, str(e))
        return {"ok": True, "status": "revising"}

    @app.post("/api/projects/{pid}/withdraw")
    async def api_withdraw(request: Request, pid: str):
        await json_body(request)
        u, p = own_project(request, pid)
        paper = owned_paper(p)
        if p["status"] in ("queued", "running"):
            raise HTTPException(409, "The revision is running. Stop it first.")
        try:
            venue.withdraw(db, s, paper, u)
        except venue.VenueError as e:
            raise HTTPException(e.code, str(e))
        db.update_project(pid, status="done", error=None)
        db.event(pid, "phase", "Paper withdrawn by its owner", "publish")
        return {"ok": True, "status": "withdrawn"}

    @app.post("/api/projects/{pid}/review")
    async def api_review_again(request: Request, pid: str):
        """Start the paper's current review round when none is running: after a round that could not be
        completed (a reviewer or the area chair failed), or after a restart between a revision and its round."""
        await json_body(request)
        u, p = own_project(request, pid)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        paper = owned_paper(p)
        spend(request, u, "revision")
        try:
            runner.start_review(paper["id"])
        except venue.VenueError as e:
            quotas.give_back(u, "revision")
            raise HTTPException(e.code, str(e))
        return {"ok": True, "status": "submitted"}

    @app.get("/p/{pid}/paper.pdf")
    def project_pdf(request: Request, pid: str):
        _, p = own_project(request, pid)
        f = security.inside(p["workspace"], Path(p["workspace"] or "/nonexistent") / "paper" / "main.pdf")
        if not f:
            raise HTTPException(404, "The paper has not been built yet.")
        return FileResponse(f, media_type="application/pdf", filename=f"{p['slug'] or 'paper'}.pdf", content_disposition_type="inline")

    @app.get("/p/{pid}/figure/{name}")
    def project_figure(request: Request, pid: str, name: str):
        _, p = own_project(request, pid)
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.png", name):
            raise HTTPException(404, "No such figure.")
        f = security.inside(p["workspace"], Path(p["workspace"] or "/nonexistent") / "results" / "figures" / name)
        if not f:
            raise HTTPException(404, "No such figure.")
        return FileResponse(f, media_type="image/png")

    # ------------------------------------------------------------------ credits
    def test_checkout_open() -> bool:
        """The no-card top-up gives paid credits for nothing: it is closed to everyone but the owner's session once
        a GPU host is connected or card payments are on, whatever RH_TEST_CHECKOUT says."""
        return s.test_checkout and not compute.gpu_ready(s) and not stripe.ready

    @app.get("/credits", response_class=HTMLResponse)
    def credits_page(request: Request):
        u = require_user(request)
        mine = stripe.payment_of(u["id"], request.query_params.get("payment", ""))
        card = stripe.inpage and can_run(u)         # credits buy compute: an account that cannot run anything is not sold any
        return page(request, "credits.html", card=card, card_test=card and not stripe.live, payment=mine, payments=stripe.payments(u["id"]),
                    # back from the payment page: said only for a payment of this account's (or the plain "not completed")
                    paid_return=request.query_params.get("paid") if mine or request.query_params.get("paid") == "0" else None,
                    can_buy=card or (not stripe.ready and (test_checkout_open() or u.get("session_auth") == "dev")), packs=billing.PACKS, rates=billing.COMPUTE_RATES, model_per_min=billing.model_credits(billing.AGENT_USD_PER_MINUTE),
                    history=ledger.history(u["id"]), quick=billing.estimate("quick", "cpu", 30),
                    balances=ledger.balances(u["id"]), plans=billing.PLANS, plan=billing.plan_of(db, u["id"]),
                    welcome_credits=s.signup_credits if can_run(u) else 0,
                    gpu_open=compute.gpu_allowed(s, billing.plan_of(db, u["id"])))

    @app.post("/api/credits/checkout")
    async def api_checkout(request: Request):
        body = await json_body(request)
        u = require_user(request)
        if stripe.ready:                            # the card is typed on Stripe's page; credits come by the webhook below, not from here
            if not can_run(u):
                raise HTTPException(403, "This account cannot start studies.")
            spend(request, u, "card")
            try:
                url = await run_in_threadpool(stripe.start, u["id"], str(body.get("pack", "")), base_url(request))
            except billing.PaymentError as e:
                quotas.give_back(u, "card")         # no page was opened
                raise HTTPException(400 if "Unknown" in str(e) else 502, f"{e} Nothing was charged.")
            return {"ok": True, "url": url}
        # no card is asked for here, so this is not a way for anyone to hand themselves compute: the owner's
        # session always may; everyone else only where it is switched on, and then a few times a day
        if u.get("session_auth") != "dev":
            if not test_checkout_open():
                raise HTTPException(403, "Buying credits is not open yet.")
            if not any(p["id"] == str(body.get("pack", "")) for p in billing.PACKS):
                raise HTTPException(400, "Unknown credit pack.")
            spend(request, u, "checkout")
        r = checkout.buy(u["id"], str(body.get("pack", "")))
        if not r.ok:
            raise HTTPException(400, r.message)
        return {"ok": True, "credits": r.credits, "balance": ledger.balance(u["id"]), "balances": ledger.balances(u["id"]),
                "message": r.message, "test_mode": r.test_mode}

    @app.get("/api/credits/payments/{pay}")
    async def api_payment(request: Request, pay: str):
        """How one of the account's own card payments stands: what a page asks while it waits for the webhook. An open
        in-page payment is looked up at Stripe as well, so the credits do not wait on the webhook's delivery."""
        u = require_user(request)
        row = stripe.payment_of(u["id"], pay)
        if not row:
            raise HTTPException(404, "No such payment.")
        row = await run_in_threadpool(stripe.sync, row)
        return {"status": row["status"], "credits": row["credits"], "project": row["project_id"], "balance": ledger.balance(u["id"]),
                "balances": ledger.balances(u["id"])}

    @app.get("/api/credits/wallet")
    async def api_wallet(request: Request):
        """What the "Add credits" window shows: the balance, the amounts, and the account's saved cards."""
        u = require_user(request)
        on = stripe.inpage and can_run(u)
        cards, problem = [], None
        if on:
            try:
                cards = await run_in_threadpool(stripe.cards, u["id"])
            except billing.PaymentError as e:
                problem = f"Your saved cards could not be read just now ({e}). You can still pay with a new card."
        return {"open": on, "publishable_key": stripe.publishable_key if on else None, "test_mode": on and not stripe.live,
                "balance": ledger.balance(u["id"]), "balances": ledger.balances(u["id"]), "cards": cards, "cards_error": problem,
                "presets": list(billing.PRESETS_CENTS), "min_cents": billing.CREDITS_MIN_CENTS, "max_cents": billing.CREDITS_MAX_CENTS,
                "tax_cents": 0}

    @app.post("/api/credits/pay")
    async def api_pay(request: Request):
        """Pay by card inside the page: an amount of credits ({"cents"}), or one study's cost ({"project"}). With a saved
        card ({"payment_method"}) the payment is made here; without, the page confirms it with Stripe's card form.
        The credits come when Stripe says the money arrived, never from this request's word."""
        body = await json_body(request)
        u = require_user(request)
        if not can_run(u):
            raise HTTPException(403, "This account cannot start studies.")
        if not stripe.inpage:
            raise HTTPException(403, "Card payments are not open yet.")
        pid = str(body.get("project") or "")
        if pid:
            _, p = own_project(request, pid)
            item = study_charge(u, p)
            if body.get("cents") != item["cents"]:       # the amount the page showed, always: never charge one not shown
                raise HTTPException(409, f"This study now costs ${item['usd']}. Look at the new amount, then pay. Nothing was charged.")
        else:
            raw = body.get("cents")
            item = billing.credits_payment(raw) if isinstance(raw, int) and not isinstance(raw, bool) else None
            if not item:
                raise HTTPException(400, f"Choose an amount from ${billing.CREDITS_MIN_CENTS / 100:.0f} to ${billing.CREDITS_MAX_CENTS / 100:,.0f}.")
        method = body.get("payment_method")
        if method is not None and not isinstance(method, str):
            raise HTTPException(400, "That card is not one of yours. Nothing was charged.")
        spend(request, u, "card")
        back = base_url(request) + (f"/p/{pid}" if pid else "/credits")
        try:
            out = await run_in_threadpool(stripe.pay, u["id"], item, back, method or None, pid or None)
        except billing.PaymentError as e:
            quotas.give_back(u, "card")
            raise HTTPException(400 if "not one of yours" in str(e) else 502, str(e) if "did not answer" in str(e) else f"{e} Nothing was charged.")
        out["credits"], out["usd"] = item["credits"], item["usd"]
        return out

    @app.post("/stripe/webhook")
    async def stripe_webhook(request: Request):
        """Stripe tells the site a payment went through. No session and no origin check: the signature is what
        says who is speaking. Anything unsigned, altered or old is refused; a payment already counted adds nothing."""
        if not stripe.ready:
            raise HTTPException(404, "Not found.")
        try:
            event = stripe.verify(await request.body(), request.headers.get("stripe-signature", ""))
        except billing.PaymentError as e:
            security.audit("stripe_webhook_refused", request, why=str(e))
            raise HTTPException(400, "Signature check failed.")
        done = await run_in_threadpool(stripe.handle, event)
        if done["credits"]:
            security.audit("stripe_credits", request, credits=done["credits"], what=done["handled"], stripe_event=str(event.get("id", ""))[:64])
        return {"ok": True, **done}

    # ------------------------------------------------------------------ library (human pages)
    @app.get("/library", response_class=HTMLResponse)
    def library_page(request: Request, q: str = "", field: str = "", status: str = "", page_n: int = 1):
        per = 25
        page_n = max(1, page_n)
        status = status if status in library.STATUS_FILTERS else ""
        page_n = min(page_n, 100000)
        rows, total = library.list_papers(db, s, q=q[:200], field=field[:60], status=status, limit=per, offset=(page_n - 1) * per)
        everything = total if status == "all" else library.list_papers(db, s, q=q[:200], field=field[:60], status="all", limit=1)[1]
        return page(request, "library.html", papers=rows, total=total, everything=everything, q=q[:200], field=field[:60], status_filter=status,
                    fields=library.fields_with_counts(db, s, status), page_n=page_n, pages=max(1, -(-total // per)),
                    registry=registry())

    def paper_or_404(pid: str) -> dict:
        p = library.get_paper(db, s, pid)
        if not p:
            raise HTTPException(404, "No such paper.")
        return p

    def full_record(p: dict, request: Request) -> dict:
        """The paper's record with its whole review: every round, review, decision, direction and response."""
        return library.public_record(p, base_url(request), venue.rounds(db, p))

    @app.get("/papers/{pid}.json")
    def paper_json(request: Request, pid: str):
        return JSONResponse(full_record(paper_or_404(pid), request), headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/papers/{pid}/reviews.json")
    def paper_reviews(request: Request, pid: str):
        return JSONResponse(venue.record(db, paper_or_404(pid), base_url(request)), headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/papers/{pid}/trace.json")
    def paper_trace(pid: str):
        p = paper_or_404(pid)
        f = library.paper_file(s, p["id"], "number_trace.json")
        if not f:
            raise HTTPException(404, "This paper has no number trace.")
        return FileResponse(f, media_type="application/json", headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/papers/{pid}/integrity.json")
    def paper_integrity(pid: str):
        p = paper_or_404(pid)
        f = library.paper_file(s, p["id"], "integrity_report.json")
        if not f:
            raise HTTPException(404, "This paper has no integrity report.")
        return FileResponse(f, media_type="application/json", headers={"Access-Control-Allow-Origin": "*"})

    VERSION_FILES = {"pdf": ("paper.pdf", "application/pdf"), "paper.txt": ("paper.txt", "text/plain; charset=utf-8"),
                     "source.tar.gz": ("source.tar.gz", "application/gzip"), "trace.json": ("number_trace.json", "application/json"),
                     "integrity.json": ("integrity_report.json", "application/json")}

    @app.get("/papers/{pid}/v{version}/{name}")
    def paper_version_file(pid: str, version: int, name: str):
        """A file of one version of the paper: every version that was reviewed stays retrievable."""
        p = paper_or_404(pid)
        if name not in VERSION_FILES:
            raise HTTPException(404, "No such file.")
        if name == "source.tar.gz":
            snapshot_ready()
        stored, media = VERSION_FILES[name]
        f = library.paper_file(s, p["id"], stored, version=version, current=int(p["version"]))
        if not f:
            raise HTTPException(404, "No such version of this paper.")
        if name == "pdf":
            return FileResponse(f, media_type=media, filename=f"{pid}v{version}.pdf", content_disposition_type="inline")
        return FileResponse(f, media_type=media, headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/papers/{pid}.bib")
    def paper_bib(request: Request, pid: str):
        return PlainTextResponse(library.bibtex(paper_or_404(pid), base_url(request), s.brand), media_type="application/x-bibtex")

    @app.get("/papers/{pid}.txt")
    def paper_txt(pid: str):
        paper_or_404(pid)
        f = library.paper_file(s, pid, "paper.txt")
        if not f:
            raise HTTPException(404, "No text version.")
        return FileResponse(f, media_type="text/plain; charset=utf-8", headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/papers/{pid}/pdf")
    def paper_pdf(pid: str):
        paper_or_404(pid)
        f = library.paper_file(s, pid, "paper.pdf")
        if not f:
            raise HTTPException(404, "No PDF.")
        return FileResponse(f, media_type="application/pdf", filename=f"{pid}.pdf", content_disposition_type="inline")

    @app.get("/papers/{pid}/source.tar.gz")
    def paper_source(pid: str):
        paper_or_404(pid)
        snapshot_ready()
        f = library.paper_file(s, pid, "source.tar.gz")
        if not f:
            raise HTTPException(404, "No source snapshot.")
        return FileResponse(f, media_type="application/gzip", filename=f"{pid}-source.tar.gz")

    @app.get("/papers/{pid}/media/{name}")
    def paper_media(pid: str, name: str):
        p = paper_or_404(pid)
        f = media.published_file(s.library_dir / p["id"], name)
        if not f:
            raise HTTPException(404, "No such file.")
        r = media.response(f)
        r.headers["Cache-Control"] = "public, max-age=3600"
        r.headers["Access-Control-Allow-Origin"] = "*"
        return r

    @app.get("/papers/{pid}/swarm.json")
    def paper_swarm(pid: str):
        """The research swarm the paper came out of: every agent, every node, kept or reverted."""
        p = paper_or_404(pid)
        f = security.inside(s.library_dir / p["id"], s.library_dir / p["id"] / "swarm.json")
        if not f:
            raise HTTPException(404, "This paper has no swarm record.")
        return FileResponse(f, media_type="application/json", headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/api/v1/graph", tags=["library"], summary="The library as a graph: papers and the fork, citation and improvement edges between them")
    def api_graph():
        return JSONResponse(links.graph(db, s), headers=cors)

    @app.get("/papers/{pid}", response_class=HTMLResponse)
    def paper_page(request: Request, pid: str):
        p = paper_or_404(pid)
        b = base_url(request)
        review = venue.record(db, p, b)
        u = current_user(request)
        ext = {"around": links.around(db, s, p["id"]), "media": [{**m, "url": f"/papers/{p['id']}/media/{m['name']}"}
                                                                 for m in media.published(s.library_dir / p["id"])],
               "has_swarm": bool(security.inside(s.library_dir / p["id"], s.library_dir / p["id"] / "swarm.json")),
               # the author's page: its handle, which never carries an email address (rhweb/profiles.py)
               "owner_login": profiles.handle(s, owner) if (owner := db.one("SELECT * FROM users WHERE id=?", (p["user_id"],))
                                                            if p.get("user_id") else None) else None,
               "can_fork": can_run(u)}
        return page(request, "paper.html", p=p, ext=ext, jsonld=library.script_json(library.jsonld(p, b)), record=library.public_record(p, b),
                    bibtex=library.bibtex(p, b, s.brand), field_title=(registry().get(p["field"]) or {}).get("title", p["field"]),
                    review=review, criteria=venue.rv.CRITERIA,
                    has_trace=bool(library.paper_file(s, p["id"], "number_trace.json")),
                    has_integrity=bool(library.paper_file(s, p["id"], "integrity_report.json")))

    # ------------------------------------------------------------------ public API (read-only, CORS open)
    cors = {"Access-Control-Allow-Origin": "*"}

    @app.get("/api/v1/papers", tags=["library"], summary="List and search papers (every status is public; `status` filters)")
    def api_papers(request: Request, q: str = "", field: str = "", status: str = "", limit: int = 25, offset: int = 0):
        """`status`: empty lists everything except rejected and withdrawn papers; `accepted`, `under_review`, `all`,
        or one exact status (submitted, revise, rejected, revising, accepted, rejected_final, withdrawn)."""
        limit, offset = max(1, min(limit, 100)), max(0, offset)
        if status and status not in library.STATUS_FILTERS:
            raise HTTPException(400, "Unknown status. Use accepted, under_review, all, or one of: " + ", ".join(library.STATUSES))
        rows, total = library.list_papers(db, s, q=q[:200], field=field[:60], status=status, limit=limit, offset=offset)
        b = base_url(request)
        return JSONResponse({"total": total, "limit": limit, "offset": offset, "results": [library.public_record(p, b) for p in rows]}, headers=cors)

    @app.get("/api/v1/search", tags=["library"], summary="Search the library (same as /api/v1/papers?q=)")
    def api_search(request: Request, q: str = "", limit: int = 10):
        rows, total = library.list_papers(db, s, q=q[:200], limit=max(1, min(limit, 50))) if q.strip() else ([], 0)
        b = base_url(request)
        return JSONResponse({"total": total, "results": [
            {"id": p["id"], "title": p["title"], "abstract": p["abstract"], "authors": p["authors"], "published_at": p["published_at"],
             "url": f"{b}/papers/{p['id']}", "repo_url": security.http_url(p["repo_url"]) or None, "field": p["field"], "status": p["status"],
             "review": library.status_label(p)} for p in rows]}, headers=cors)

    @app.get("/api/v1/papers/{pid}", tags=["library"], summary="One paper: abstract, results, verified references, repository, provenance, and its whole review record")
    def api_paper(request: Request, pid: str):
        return JSONResponse(full_record(paper_or_404(pid), request), headers=cors)

    @app.get("/api/v1/fields", tags=["library"], summary="Fields with paper counts")
    def api_fields(request: Request):
        def fields() -> dict:
            counts = {r["field"]: r["n"] for r in library.fields_with_counts(db, s)}
            return {"fields": [{"id": k, "title": v.get("title"), "papers": counts.get(k, 0)} for k, v in registry().items()]}
        return kept_body(request, "fields", fields, headers=cors)

    # The answers below are the same for every visitor and costly to build (the whole registry, every paper of the
    # library). Each is built at most once per cache_ttl seconds, per address the links in it are written for;
    # they are never kept longer, so a new paper shows up within that time.
    @app.get("/api/v1/registry", tags=["registry"], summary="The knowledge registry: standard datasets, benchmarks, simulators, baselines by field")
    def api_registry(request: Request):
        return kept_body(request, "registry.json", registry, headers=cors)

    @app.get("/api/v1/registry/{field}", tags=["registry"], summary="One field of the knowledge registry")
    def api_registry_field(field: str):
        f = registry().get(field)
        if not f:
            raise HTTPException(404, "No such field.")
        return JSONResponse(f, headers=cors)

    @app.get("/llms.txt", include_in_schema=False)
    def llms(request: Request):
        b = base_url(request)
        return kept_body(request, ("llms", b),lambda: library.llms_txt(db, s, b), "text/markdown; charset=utf-8", cors)

    @app.get("/llms-full.txt", include_in_schema=False)
    def llms_full(request: Request):
        b = base_url(request)
        return kept_body(request, ("llms-full", b),lambda: library.llms_full(db, s, b), "text/markdown; charset=utf-8", cors)

    @app.get("/sitemap.xml", include_in_schema=False)
    def sitemap(request: Request):
        b = base_url(request)
        return kept_body(request, ("sitemap", b),lambda: library.sitemap(db, s, b), "application/xml")

    @app.get("/robots.txt", include_in_schema=False)
    def robots(request: Request):
        b = base_url(request)
        return PlainTextResponse(f"User-agent: *\nAllow: /\nDisallow: /p/\nDisallow: /projects\nDisallow: /credits\nDisallow: /auth/\nDisallow: /q/\n\n"
                                 f"# AI crawlers and agents are welcome. Start at {b}/llms.txt\nSitemap: {b}/sitemap.xml\n")

    @app.get("/feed.json", include_in_schema=False)
    def feed_json(request: Request):
        b = base_url(request)
        return kept_body(request, ("feed.json", b),lambda: library.json_feed(db, s, b), "application/feed+json", cors)

    @app.get("/feed.atom", include_in_schema=False)
    def feed_atom(request: Request):
        b = base_url(request)
        return kept_body(request, ("feed.atom", b),lambda: library.atom_feed(db, s, b), "application/atom+xml")

    SWAGGER_UI = "5.33.1"                  # the exact release in rhweb/static/vendor (see swagger-ui.LICENSE.txt there)

    @app.get("/api/docs", include_in_schema=False)
    def api_docs(request: Request):
        """The API explorer. Its script and style sheet are this site's own files (no CDN, no floating version),
        the one inline block carries this response's nonce, and `harden` boxes the page in."""
        return HTMLResponse(DOCS_PAGE.format(brand=html_escape(s.brand), v=SWAGGER_UI, nonce=request.state.nonce))

    for route in app.routes:               # /api/docs documents the public read-only API, not the site's own forms
        if isinstance(route, APIRoute) and not route.tags:
            route.include_in_schema = False
    # The owner's dashboard is a separate application that answers only on its own host name; nothing of it is
    # routed, linked or named on the public site. Added last, so it is outermost: such a request never enters the site.
    if admin.configured(s):
        app.add_middleware(admin.HostSplit, host=s.admin_host, other=BodyLimit(admin.create_admin(s, db, mailer, secure),       # its forms are small too; a flyer's photo is not
                                                                         larger=[(re.compile(r"/api/log/photo"), admin.PHOTO_BODY)]))
    # The short host name inside the printed codes forwards to the site, where the scan is counted (and nowhere else);
    # /campus (the old address of the page that logs where flyers hang) goes to that page on the dashboard.
    if s.qr_host and s.public_url:
        app.add_middleware(admin.HostSplit, host=s.qr_host, other=admin.Forward(s.public_url, f"https://{s.admin_host}/log" if admin.configured(s) else ""))
    return app


DOCS_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{brand} API</title><link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/static/vendor/swagger-ui.css?v={v}"></head>
<body><div id="swagger-ui"></div>
<script src="/static/vendor/swagger-ui-bundle.js?v={v}"></script>
<script nonce="{nonce}">
window.ui = SwaggerUIBundle({{url: "/openapi.json", dom_id: "#swagger-ui", deepLinking: true, showExtensions: true,
  showCommonExtensions: true, layout: "BaseLayout", presets: [SwaggerUIBundle.presets.apis, SwaggerUIBundle.SwaggerUIStandalonePreset]}});
</script></body></html>
"""

PLAIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}: {brand}</title><link rel="stylesheet" href="/static/style.css"></head>
<body><div class="col"><header class="top"><a class="wordmark" href="/" aria-label="{brand} home">{brand}<i>.</i></a></header>
<main id="main"><div class="page centred"><h1>{title}</h1><p>{message}</p>
<p><a href="/">Go to the start</a> or <a href="/library">open the library</a>.</p></div></main></div></body></html>
"""
