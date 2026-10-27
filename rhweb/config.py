"""Settings for the web platform. Everything comes from the environment (RH_*), with secrets that
must survive restarts (session key, token-encryption key, dev access code) generated once into
<data dir>/secrets.json (mode 0600)."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parent.parent


def _split(s: str | None) -> set[str]:
    return {x.strip().lower() for x in (s or "").split(",") if x.strip()}


@dataclass
class Settings:
    brand: str = "Stemma"
    pen_names: bool = False                # bylines of autonomous studies are realistic pen names, not codenames (RH_PEN_NAMES=1; rhweb/pennames.py)
    tagline: str = "Research has changed."
    data_dir: Path = HARNESS_ROOT / "data"
    agent_backend: str = "mock"            # mock | claude
    claude_bin: str = "claude"
    claude_model: str = "opus"             # the research run
    claude_fast_model: str = "sonnet"      # clarifying questions and the brief
    # no job_timeout_s: a run has no time limit (RH_JOB_TIMEOUT retired Oct 15 2026, ignored when set)
    model_price_mult: float = 0.33         # credits for a run's model usage: its tokens at list price x this (rhweb/billing.py)
    max_concurrent_jobs: int = 1           # studies and revisions running at once; the rest wait in line (rhweb/queue.py)
    max_runs_per_user: int = 0             # of those, how many may be one account's (0: no limit of its own)
    max_queue: int = 200                   # runs that may wait in line; a start beyond it is refused (0: no limit)
    queue_timeout_s: int = 86400           # a run that has waited this long for a place fails, uncharged (0: waits forever)
    queue_order: str = "fifo"              # fifo: first come, first served | fair: accounts take turns (docs/QUEUE.md)
    queue_url: str = ""                    # a Postgres address keeps the line there (rhweb/pgqueue.py); empty: this server's memory and database
    queue_site: str = "default"            # which deployment the rows of that database belong to
    auto_start: bool = False               # retired (Oct 15 2026): a study waits for its owner to confirm the estimate before anything is held; read, never used
    max_intake: int = 3                    # question, brief and chat calls to the model at once; the rest wait their turn
    run_threads: int = 2                   # threads a numeric library may use inside one run
    # ---- model work on another machine (rhweb/remote.py, rhweb/executor.py); docs/EXECUTOR.md
    executor: str = "local"                # local: this server runs the model CLIs | remote: an executor takes that work, this server runs none
    executor_token: str = ""               # the executor's secret, when this server may hold it
    executor_token_sha256: str = ""        # or only its SHA-256, which is all the site needs
    remote_max_mb: int = 2048              # the largest study folder that travels between site and executor
    # ---- kernel limits for one run's process tree (rhweb/agent/limits.py); docs/DEPLOY.md
    run_limits: str = "auto"               # auto: applied where RH_CGROUP_ROOT allows | require: no limits, no run | off
    cgroup_root: str = ""                  # a cgroup v2 directory handed to the server; empty: no kernel limits
    run_cpus: float = 2.0                  # cores one run may use (0: no cap)
    run_memory_mb: int = 3072              # hard memory limit of one run (0: no cap)
    run_pids: int = 512                    # processes and threads one run may have (0: no cap)
    run_github: str = "platform"           # platform: the agent has no GitHub login, the platform mirrors | token: the run gets
                                           # its owner's token for its own repository, wiped at the end (rhweb/agent/gitcred.py)
    github_client_id: str = ""
    github_client_secret: str = ""
    google_client_id: str = ""             # "Continue with Google" (rhweb/google.py): the OAuth web client's id and secret
    google_client_secret: str = ""
    hosted_github_owner: str = ""          # the platform's GitHub account or organisation that keeps the repositories of
    hosted_github_token: str = ""          # people who signed in without GitHub, and a token that may create repositories there
    env_label: str = ""                    # a band on every page naming a copy that is not the real site ("Staging")
    hosted_github_prefix: str = ""         # put before every hosted repository's name ("staging-" on the staging site)
    allowed_users: set[str] = field(default_factory=set)   # obsolete since open sign-up (Oct 17 2026): read, used by nothing
    dev_login: bool = True                 # access-code sign-in that acts as this machine's `gh` account
    public_url: str = ""                   # canonical base URL; empty = derive from each request
    signup_credits: int = 500              # the free allowance of a new account: pays for CPU studies only (rhweb/billing.py)
    stripe_publishable_key: str = ""       # Stripe publishable key (pk_test_... / pk_live_...): the in-page card form (Stripe.js) needs it
    stripe_secret_key: str = ""            # Stripe API key (sk_test_... or sk_live_...); with the webhook secret it switches card payments on
    stripe_webhook_secret: str = ""        # the signing secret of the webhook endpoint (whsec_...)
    stripe_tax: bool = False               # let Stripe Tax add sales tax at checkout (RH_STRIPE_TAX=1; needs Stripe Tax set up in the dashboard)
    stripe_live: bool = False              # a live key takes real money: it is ignored unless this is set (RH_STRIPE_LIVE=1)
    pending_grants: str = ""               # "login=credits,..." the owner's grants applied once at start (RH_PENDING_GRANTS; docs/BILLING.md)
    gpu_backend: str = ""                  # the GPU host GPU studies run on; empty = GPU studies are closed (rhweb/compute.py)
    gpu_margin: float = 1.4                # GPU price = the provider's cost x this (RH_GPU_MARGIN; docs/GPU.md)
    gpu_job_cap: int = 5000                # credits one GPU job may use at most ($50; RH_GPU_JOB_CAP)
    gpu_user_daily_cap: int = 20000        # credits one account's GPU jobs may use per UTC day ($200; RH_GPU_USER_DAILY_CAP)
    gpu_max_seconds: int = 4 * 3600        # longest GPU job (RH_GPU_MAX_SECONDS); the provider kills the box at this too
    gpu_max_per_user: int = 1              # GPUs at once per account (Pro: twice this; RH_GPU_MAX_PER_USER)
    gpu_max_total: int = 4                 # GPUs at once across the site (RH_GPU_MAX_TOTAL)
    gpu_image: str = "pytorch/pytorch:2.4.1-cuda12.1-cudnn9-runtime"    # the container a GPU job runs in (RH_GPU_IMAGE)
    modal_app: str = "stemma-gpu"          # the Modal app GPU sandboxes are made under (RH_MODAL_APP); keys: MODAL_TOKEN_ID/SECRET
    pro_price_cents: int = 2000            # the Pro plan, per month (RH_PRO_PRICE_CENTS)
    pro_monthly_credits: int = 2000        # paid credits each paid Pro invoice adds (RH_PRO_MONTHLY_CREDITS)
    study_classes: tuple = ("cpu-mac",)    # the capability list (RH_STUDY_CLASSES): cpu-mac, cpu-linux, gpu; only these are ever offered
    show_demo_papers: bool = False         # list papers produced by the mock backend in the library
    hidden_papers: frozenset = frozenset() # paper ids kept out of every public view; nothing of them is deleted (RH_HIDDEN_PAPERS)
    min_pages: int = 4                     # a paper shorter than this is not publishable; there is no maximum
    # ---- the venue's review (rhweb/review.py); docs/REVIEW.md
    accept_threshold: float = 7.0          # mean overall score of the panel needed to accept
    revise_floor: float = 5.0              # round 1: at or above is "revise", below is "reject" (both get one revision)
    criterion_floor: float = 5.0           # every criterion's panel mean
    soundness_floor: float = 6.0           # the panel mean of soundness
    min_reviews: int = 2                   # valid reviews a round needs
    accept_rule: str = "full"              # "full", "checks" or "overall": what acceptance asks for (RH_ACCEPT_RULE; docs/REVIEW.md)
    redecide: bool = False                 # at start, decide stored rounds again where the rule has changed since (RH_REDECIDE=1)
    review_panel: str = "anthropic:opus,openai:codex"     # one seat per model family: family:model, comma separated
    review_chair: str = "anthropic:opus"   # the area chair, its own session
    max_reviews: int = 2                   # review rounds running at once (model calls; separate from study slots)
    max_rounds: int = 2                    # rounds a paper gets: the last one is final (accept or reject)
    review_timeout_s: int = 0              # per reviewer and per meta-review, seconds; 0: no time limit (the default)
    mock_review: str = "accept"            # flow of the demo backend's mock panel: accept | revise | reject | revise-reject | reject-accept
    rate_read: int = 300                   # page and API reads per minute from one address (0: no limit)
    rate_write: int = 40                   # form posts and other state changes per minute from one address (0: no limit)
    cookie_secure: bool = False            # send the session cookie over https only; always on when public_url is https
    cache_ttl: int = 30                    # seconds the public, signed-out answers that are costly to build are kept (0: never)
    trusted_hosts: set[str] = field(default_factory=lambda: {"127.0.0.1", "localhost", "[::1]"})   # Host names the GitHub
                                           # sign-in may return to when there is no public_url (never X-Forwarded-Host)
    python_bin: str = ""                   # interpreter with the scientific stack for experiments
    session_secret: str = ""
    token_key: str = ""
    dev_code: str = ""
    # ---- limits per account and per address (rhweb/security.py); docs/SECURITY.md
    daily_studies: int = 3                 # new studies one account may start in 24 hours (0: no limit)
    daily_chats: int = 60                  # questions to the study assistant per account in 24 hours
    daily_revisions: int = 6               # revisions and review rounds an account may start in 24 hours
    daily_card_checkouts: int = 20         # card payment pages one account may open in 24 hours
    daily_checkouts: int = 2               # test-mode credit top-ups per account in 24 hours
    daily_starts: int = 6                  # runs one account may start in 24 hours: first runs and restarts of failed or stopped ones
    max_active_studies: int = 2            # studies one account may have in progress at once
    quota_exempt: set[str] = field(default_factory=set)    # logins the daily limits do not apply to (the owner)
    test_checkout: bool = False            # the no-card top-up button; off with a model backend unless switched on
    github_scopes: str = "repo read:user"  # what the GitHub sign-in asks for
    # ---- outgoing mail (rhweb/mail.py): sign-in PINs and notes. Nothing is sent without mail_from and one way out
    mail_from: str = ""                    # the sender, e.g. "Stemma <invites@stemma.pub>"
    mail_notify: str = ""                  # the owner's address: a note for every new request for an invitation
    resend_api_key: str = ""               # way out 1: Resend's HTTP API
    smtp_host: str = ""                    # way out 2: an SMTP account (587 with STARTTLS, or 465)
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_daily: int = 90                   # mails the site sends in 24 hours at most (0: no limit)
    # ---- the owner's dashboard (rhweb/admin.py), served on its own host name and nowhere else. Off unless host and hash are set
    admin_host: str = ""                   # e.g. admin.example.org
    admin_pass_hash: str = ""              # scrypt hash of the passphrase (`rhweb admin-setup` makes one); never the passphrase
    admin_totp_secret: str = ""            # base32 secret of an authenticator app: with it, signing in takes its six digits too
    qr_host: str = ""                      # a short host name printed in QR codes (go.example.org): it only forwards /q/<code> to the site
    admin_tz: str = "America/New_York"     # the time zone the dashboard's days are cut in
    git_mirror: str = ""                   # a plain git remote per study, mirrored like the GitHub repository: a path or URL
                                           # template with {login}, {slug}, {id} (docs/GITHUB.md)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "platform.db"

    @property
    def workspaces_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def library_dir(self) -> Path:
        return self.data_dir / "library"

    @property
    def review_copies_dir(self) -> Path:
        """Where the read-only copy of a submission lives while a round reads it (removed afterwards)."""
        return self.data_dir / "review-copies"

    @property
    def github_enabled(self) -> bool:
        return bool(self.github_client_id)

    @property
    def github_web_flow(self) -> bool:
        return bool(self.github_client_id and self.github_client_secret)

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


def _load_secrets(data_dir: Path) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    p = data_dir / "secrets.json"
    cur = {}
    if p.exists():
        try:
            cur = json.loads(p.read_text())
        except ValueError:
            cur = {}
    changed = False
    if not cur.get("session_secret"):
        cur["session_secret"] = secrets.token_urlsafe(48)
        changed = True
    if not cur.get("token_key"):
        from cryptography.fernet import Fernet
        cur["token_key"] = Fernet.generate_key().decode()
        changed = True
    if not cur.get("dev_code"):
        # XXX-XXX, six unambiguous letters; rate-limited at the door
        alphabet = "abcdefghjkmnpqrstuvwxyz"
        cur["dev_code"] = "-".join("".join(secrets.choice(alphabet) for _ in range(3)) for _ in range(2))
        changed = True
    if changed:
        p.write_text(json.dumps(cur, indent=2) + "\n")
        os.chmod(p, 0o600)
    return cur


def _price_mult(raw: str | None) -> float:
    """RH_MODEL_PRICE_MULT: a finite number from 0 to 100; anything else is the default, 0.33."""
    try:
        v = float(raw) if raw not in (None, "") else 0.33
    except ValueError:
        return 0.33
    return v if 0 <= v <= 100 and v == v else 0.33


def load_settings(env: dict | None = None) -> Settings:
    e = os.environ if env is None else env
    data_dir = Path(e.get("RH_DATA_DIR") or (HARNESS_ROOT / "data")).expanduser().resolve()
    sec = _load_secrets(data_dir)
    run_limits = (e.get("RH_RUN_LIMITS") or "auto").strip().lower()
    if run_limits not in ("auto", "require", "off"):       # a mistyped "require" must not quietly mean "auto"
        raise ValueError(f"RH_RUN_LIMITS must be auto, require or off (it is {run_limits!r})")
    queue_order = (e.get("RH_QUEUE_ORDER") or "fifo").strip().lower()
    if queue_order not in ("fifo", "fair"):
        raise ValueError(f"RH_QUEUE_ORDER must be fifo or fair (it is {queue_order!r})")
    executor = (e.get("RH_EXECUTOR") or "local").strip().lower()
    if executor not in ("local", "remote"):
        raise ValueError(f"RH_EXECUTOR must be local or remote (it is {executor!r})")
    queue_url = (e.get("RH_QUEUE_URL") or "").strip()
    if queue_url and queue_order == "fair":
        raise ValueError("RH_QUEUE_ORDER=fair is kept in memory only: unset RH_QUEUE_URL, or use fifo")
    run_github = (e.get("RH_RUN_GITHUB") or "platform").strip().lower()
    if run_github not in ("platform", "token"):
        raise ValueError(f"RH_RUN_GITHUB must be platform or token (it is {run_github!r})")
    s = Settings(
        brand=e.get("RH_BRAND", "Stemma"),
        pen_names=(e.get("RH_PEN_NAMES") or "0").strip().lower() in ("1", "true", "yes"),
        tagline=e.get("RH_TAGLINE", "Research has changed."),
        data_dir=data_dir,
        agent_backend=e.get("RH_AGENT", "mock"),
        claude_bin=e.get("RH_CLAUDE_BIN") or shutil.which("claude") or "claude",
        claude_model=e.get("RH_CLAUDE_MODEL", "opus"),
        claude_fast_model=e.get("RH_CLAUDE_FAST_MODEL", "sonnet"),
        model_price_mult=_price_mult(e.get("RH_MODEL_PRICE_MULT")),
        max_concurrent_jobs=max(1, int(e.get("RH_MAX_JOBS", "1"))),
        max_runs_per_user=max(0, int(e.get("RH_MAX_RUNS_PER_USER", "0"))),
        max_queue=max(0, int(e.get("RH_MAX_QUEUE", "200"))),
        queue_timeout_s=max(0, int(e.get("RH_QUEUE_TIMEOUT", "86400"))),
        queue_order=queue_order,
        queue_url=queue_url,
        queue_site=(e.get("RH_QUEUE_SITE") or "default").strip()[:60] or "default",
        auto_start=e.get("RH_AUTO_START", "0") in ("1", "true", "yes"),
        max_intake=max(1, int(e.get("RH_MAX_INTAKE", "3"))),
        run_threads=max(1, int(e.get("RH_RUN_THREADS", "2"))),
        executor=executor,
        executor_token=(e.get("RH_EXECUTOR_TOKEN") or "").strip(),
        executor_token_sha256=(e.get("RH_EXECUTOR_TOKEN_SHA256") or "").strip().lower(),
        remote_max_mb=max(1, int(e.get("RH_REMOTE_MAX_MB", "2048"))),
        run_limits=run_limits,
        run_github=run_github,
        cgroup_root=(e.get("RH_CGROUP_ROOT") or "").strip(),
        run_cpus=max(0.0, float(e.get("RH_RUN_CPUS", "2"))),
        run_memory_mb=max(0, int(e.get("RH_RUN_MEMORY_MB", "3072"))),
        run_pids=max(0, int(e.get("RH_RUN_PIDS", "512"))),
        github_client_id=e.get("RH_GITHUB_CLIENT_ID", ""),
        github_client_secret=e.get("RH_GITHUB_CLIENT_SECRET", ""),
        google_client_id=(e.get("RH_GOOGLE_CLIENT_ID") or "").strip(),
        google_client_secret=(e.get("RH_GOOGLE_CLIENT_SECRET") or "").strip(),
        hosted_github_owner=(e.get("RH_HOSTED_GITHUB_OWNER") or "").strip(),
        hosted_github_token=(e.get("RH_HOSTED_GITHUB_TOKEN") or "").strip(),
        env_label=(e.get("RH_ENV_LABEL") or "").strip()[:40],
        hosted_github_prefix=re.sub(r"[^A-Za-z0-9-]", "", e.get("RH_HOSTED_GITHUB_PREFIX") or "")[:20],
        allowed_users=_split(e.get("RH_ALLOWED_USERS")),
        dev_login=e.get("RH_DEV_LOGIN", "1") not in ("0", "false", "no"),
        public_url=(e.get("RH_PUBLIC_URL") or "").rstrip("/"),
        signup_credits=int(e.get("RH_SIGNUP_CREDITS", "500")),
        gpu_backend=(e.get("RH_GPU_BACKEND") or "").strip().lower(),
        gpu_margin=max(1.0, float(e.get("RH_GPU_MARGIN", "1.4"))),
        gpu_job_cap=int(e.get("RH_GPU_JOB_CAP", "5000")),
        gpu_user_daily_cap=int(e.get("RH_GPU_USER_DAILY_CAP", "20000")),
        gpu_max_seconds=int(e.get("RH_GPU_MAX_SECONDS", str(4 * 3600))),
        gpu_max_per_user=int(e.get("RH_GPU_MAX_PER_USER", "1")),
        gpu_max_total=int(e.get("RH_GPU_MAX_TOTAL", "4")),
        gpu_image=(e.get("RH_GPU_IMAGE") or "pytorch/pytorch:2.4.1-cuda12.1-cudnn9-runtime").strip(),
        modal_app=(e.get("RH_MODAL_APP") or "stemma-gpu").strip(),
        pro_price_cents=int(e.get("RH_PRO_PRICE_CENTS", "2000")),
        pro_monthly_credits=int(e.get("RH_PRO_MONTHLY_CREDITS", "2000")),
        study_classes=tuple(c for c in ("cpu-mac", "cpu-linux", "gpu") if c in _split(e.get("RH_STUDY_CLASSES") or "cpu-mac")) or ("cpu-mac",),
        pending_grants=(e.get("RH_PENDING_GRANTS") or "").strip(),
        stripe_secret_key=(e.get("RH_STRIPE_SECRET_KEY") or "").strip(),
        stripe_publishable_key=(e.get("RH_STRIPE_PUBLISHABLE_KEY") or "").strip(),
        stripe_webhook_secret=(e.get("RH_STRIPE_WEBHOOK_SECRET") or "").strip(),
        stripe_live=e.get("RH_STRIPE_LIVE", "0") in ("1", "true", "yes"),
        stripe_tax=e.get("RH_STRIPE_TAX", "0") in ("1", "true", "yes"),
        show_demo_papers=e.get("RH_SHOW_DEMO", "0") in ("1", "true", "yes"),
        hidden_papers=frozenset(i for i in _split(e.get("RH_HIDDEN_PAPERS")) if re.fullmatch(r"lib-\d{4}-\d{5}", i)),
        # an https address means https cookies and HSTS, whatever RH_COOKIE_SECURE says: forgetting the switch must not weaken the site
        cookie_secure=e.get("RH_COOKIE_SECURE", "0") in ("1", "true", "yes") or (e.get("RH_PUBLIC_URL") or "").strip().lower().startswith("https://"),
        cache_ttl=max(0, int(e.get("RH_CACHE_TTL", "30"))),
        trusted_hosts=_split(e.get("RH_TRUSTED_HOSTS")) | {"127.0.0.1", "localhost", "[::1]"},
        min_pages=int(e.get("RH_MIN_PAGES", "4")),
        rate_read=max(0, int(e.get("RH_RATE_READ", "300"))),
        rate_write=max(0, int(e.get("RH_RATE_WRITE", "40"))),
        accept_threshold=float(e.get("RH_ACCEPT_THRESHOLD", "7.0")),
        revise_floor=min(float(e.get("RH_REVISE_FLOOR", "5.0")), float(e.get("RH_ACCEPT_THRESHOLD", "7.0"))),   # never above the bar
        criterion_floor=float(e.get("RH_CRITERION_FLOOR", "5.0")),
        soundness_floor=float(e.get("RH_SOUNDNESS_FLOOR", "6.0")),
        min_reviews=int(e.get("RH_MIN_REVIEWS", "2")),
        accept_rule=(e.get("RH_ACCEPT_RULE") or "full").strip().lower(),
        redecide=(e.get("RH_REDECIDE") or "0").strip().lower() in ("1", "true", "yes"),
        review_panel=e.get("RH_REVIEW_PANEL") or "anthropic:opus,openai:codex",
        review_chair=e.get("RH_REVIEW_CHAIR") or "anthropic:opus",
        max_reviews=max(1, int(e.get("RH_MAX_REVIEWS", "2"))),
        max_rounds=max(1, int(e.get("RH_MAX_ROUNDS", "2"))),
        review_timeout_s=max(0, int(e.get("RH_REVIEW_TIMEOUT") or "0")),
        mock_review=(e.get("RH_MOCK_REVIEW") or "accept").strip().lower(),
        python_bin=e.get("RH_PYTHON") or "",
        session_secret=e.get("RH_SESSION_SECRET") or sec["session_secret"],
        token_key=sec["token_key"],
        dev_code=e.get("RH_DEV_CODE") or sec["dev_code"],
        daily_studies=max(0, int(e.get("RH_DAILY_STUDIES", "3"))),
        daily_chats=max(0, int(e.get("RH_DAILY_CHATS", "60"))),
        daily_revisions=max(0, int(e.get("RH_DAILY_REVISIONS", "6"))),
        daily_checkouts=max(0, int(e.get("RH_DAILY_CHECKOUTS", "2"))),
        daily_card_checkouts=max(0, int(e.get("RH_DAILY_CARD_CHECKOUTS", "20"))),
        daily_starts=max(0, int(e.get("RH_DAILY_STARTS", "6"))),
        max_active_studies=max(0, int(e.get("RH_MAX_ACTIVE_STUDIES", "2"))),
        quota_exempt=_split(e.get("RH_QUOTA_EXEMPT")),
        test_checkout=e.get("RH_TEST_CHECKOUT", "1" if e.get("RH_AGENT", "mock") == "mock" else "0") in ("1", "true", "yes"),
        github_scopes=" ".join((e.get("RH_GITHUB_SCOPES") or "repo read:user").split()),
        git_mirror=(e.get("RH_GIT_MIRROR") or "").strip(),
        mail_from=(e.get("RH_MAIL_FROM") or "").strip(),
        mail_notify=(e.get("RH_MAIL_NOTIFY") or "").strip(),
        resend_api_key=(e.get("RH_RESEND_API_KEY") or "").strip(),
        smtp_host=(e.get("RH_SMTP_HOST") or "").strip(),
        smtp_port=int(e.get("RH_SMTP_PORT") or "587"),
        smtp_user=(e.get("RH_SMTP_USER") or "").strip(),
        smtp_password=e.get("RH_SMTP_PASSWORD") or "",
        mail_daily=max(0, int(e.get("RH_MAIL_DAILY") or "90")),
        admin_host=(e.get("RH_ADMIN_HOST") or "").strip().lower().rstrip("."),
        admin_pass_hash=(e.get("RH_ADMIN_PASS_HASH") or "").strip(),
        admin_totp_secret="".join((e.get("RH_ADMIN_TOTP_SECRET") or "").split()).upper(),
        admin_tz=(e.get("RH_ADMIN_TZ") or "America/New_York").strip(),
        qr_host=(e.get("RH_QR_HOST") or "").strip().lower().rstrip("."),
    )
    for d in (s.workspaces_dir, s.library_dir, s.review_copies_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s
