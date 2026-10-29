"""SQLite storage. Connections per call or explicit synchronous scope; WAL, plain SQL and JSON text."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import blind

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  login TEXT UNIQUE NOT NULL,
  name TEXT, avatar_url TEXT,
  auth TEXT NOT NULL,              -- github | dev | google
  token_enc TEXT,                  -- encrypted GitHub OAuth token (github auth only)
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  seed TEXT NOT NULL,
  title TEXT, slug TEXT, field TEXT, subfield TEXT,
  status TEXT NOT NULL,            -- clarifying | awaiting_answers | briefing | awaiting_approval | queued | running | done | failed | cancelled
  phase TEXT,                      -- current pipeline station while running
  questions TEXT, answers TEXT, brief TEXT,
  venue TEXT NOT NULL DEFAULT 'ieee-icra',
  backend TEXT NOT NULL,
  workspace TEXT, repo_full_name TEXT, repo_url TEXT, repo_private INTEGER DEFAULT 1,
  est_credits INTEGER DEFAULT 0, charged_credits INTEGER DEFAULT 0,
  attempts INTEGER DEFAULT 0,
  checks TEXT,                     -- JSON: result of the final verification
  error TEXT, paper_id TEXT,
  created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS projects_user ON projects(user_id, created);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(id),
  ts TEXT NOT NULL, phase TEXT, kind TEXT NOT NULL, message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_project ON events(project_id, id);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  ts TEXT NOT NULL, delta INTEGER NOT NULL,
  kind TEXT NOT NULL,              -- grant | grant_paid | purchase | purchase_test | refund | dispute | dispute_won | hold | release | charge
  project_id TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS ledger_user ON ledger(user_id);
CREATE TABLE IF NOT EXISTS payments (              -- one row per card payment page we opened (rhweb/billing.py: StripeCheckout)
  id TEXT PRIMARY KEY,             -- our own name for the payment (also in the processor's metadata)
  user_id INTEGER NOT NULL REFERENCES users(id),
  pack TEXT NOT NULL, credits INTEGER NOT NULL, amount INTEGER NOT NULL,     -- amount in cents, before tax
  session_id TEXT UNIQUE, payment_intent TEXT,
  status TEXT NOT NULL,            -- open | paid | failed | expired | unfulfilled | refunded | disputed | dispute_lost
  refunded INTEGER NOT NULL DEFAULT 0,             -- the share of the pack's credits that refunds have reached (it only grows)
  receipt_url TEXT, livemode INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS payments_user ON payments(user_id, created);
CREATE INDEX IF NOT EXISTS payments_intent ON payments(payment_intent);
CREATE TABLE IF NOT EXISTS stripe_events (id TEXT PRIMARY KEY, type TEXT, ts TEXT NOT NULL);   -- webhook events already acted on
CREATE TABLE IF NOT EXISTS stripe_parked (         -- a refund or dispute for a payment not known here yet, kept until it is
  id INTEGER PRIMARY KEY AUTOINCREMENT, payment_intent TEXT NOT NULL, kind TEXT NOT NULL, obj TEXT NOT NULL, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stripe_parked_intent ON stripe_parked(payment_intent);
CREATE TABLE IF NOT EXISTS stripe_disputes (       -- what Stripe has said about each dispute of a payment (event times, its clock)
  id TEXT PRIMARY KEY, pay TEXT NOT NULL, opened_at INTEGER, closed_at INTEGER, lost INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS stripe_disputes_pay ON stripe_disputes(pay);
CREATE TABLE IF NOT EXISTS stripe_customers (      -- the Stripe customer that keeps an account's saved cards, one per mode (test, live)
  user_id INTEGER NOT NULL, livemode INTEGER NOT NULL, customer TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY (user_id, livemode)
);
CREATE TABLE IF NOT EXISTS papers (
  id TEXT PRIMARY KEY,             -- lib-YYMM-NNNNN
  project_id TEXT, user_id INTEGER,
  title TEXT NOT NULL, abstract TEXT NOT NULL,
  authors TEXT NOT NULL,           -- JSON list
  field TEXT, subfield TEXT, keywords TEXT,
  venue TEXT, license TEXT,
  repo_url TEXT, commit_sha TEXT,
  metrics TEXT, citations TEXT, provenance TEXT, ai TEXT,
  limitations TEXT,
  status TEXT NOT NULL DEFAULT 'published',
  version INTEGER NOT NULL DEFAULT 1,
  published_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS papers_field ON papers(field, published_at);
CREATE TABLE IF NOT EXISTS paper_seq (yymm TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reviews (               -- the public record of a paper's review, one row per step
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id TEXT NOT NULL,
  round INTEGER NOT NULL,
  kind TEXT NOT NULL,              -- integrity | review | meta_review | decision | direction | response | withdrawal
  author TEXT,                     -- JSON: the seat {label: "Reviewer N" | "Area chair"}, or the person {login, name}
  body TEXT NOT NULL,              -- JSON
  created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_paper ON reviews(paper_id, round, id);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL REFERENCES projects(id),
  ts TEXT NOT NULL, role TEXT NOT NULL,   -- user | assistant
  text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_project ON messages(project_id, id);
CREATE TABLE IF NOT EXISTS login_attempts (ip TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS access_requests (       -- people who asked to be invited (rhweb requests)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT UNIQUE NOT NULL,
  idea TEXT, login TEXT,
  ip TEXT, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS swarm_items (            -- a study's research swarm as it runs (rh/swarm.py): its agents and every node
  project_id TEXT NOT NULL,
  kind TEXT NOT NULL,              -- node | agent | meta
  item_id TEXT NOT NULL,
  data TEXT NOT NULL,              -- JSON
  updated TEXT NOT NULL,
  PRIMARY KEY (project_id, kind, item_id)
);
CREATE TABLE IF NOT EXISTS swarm_steer (            -- a person's direction on a node of the swarm, until the run has taken it
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  action TEXT NOT NULL,            -- follow | adjust | avoid
  text TEXT NOT NULL,
  user_id INTEGER,
  created TEXT NOT NULL,
  taken TEXT                       -- when the run picked it up (NULL: waiting)
);
CREATE INDEX IF NOT EXISTS swarm_steer_project ON swarm_steer(project_id, id);
CREATE TABLE IF NOT EXISTS site_flags (             -- switches the owner flips at run time, without a deploy (rhweb/swarm.py: the kill switch)
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated TEXT NOT NULL,
  note TEXT
);
CREATE TABLE IF NOT EXISTS swarm_starts (           -- every start of a study that explores as a swarm: the daily limit per account
  user_id INTEGER NOT NULL,
  project_id TEXT NOT NULL,
  level TEXT NOT NULL,
  at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS swarm_starts_user ON swarm_starts(user_id, at);
CREATE TABLE IF NOT EXISTS paper_links (            -- the library as a graph: forks, citations and improvements between papers here
  src TEXT NOT NULL,               -- the newer paper
  dst TEXT NOT NULL,               -- the paper it builds on
  kind TEXT NOT NULL,              -- fork | cites | improves | replicates
  note TEXT,
  created TEXT NOT NULL,
  PRIMARY KEY (src, dst, kind)
);
CREATE INDEX IF NOT EXISTS paper_links_dst ON paper_links(dst, kind);
CREATE TABLE IF NOT EXISTS god_proposals (          -- what the cross-study learner proposes (rhweb/god.py); a person decides
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created TEXT NOT NULL,
  kind TEXT NOT NULL,              -- priors | prompt
  scope TEXT,                      -- the field it is for ('*': every field)
  title TEXT NOT NULL,
  body TEXT NOT NULL,              -- JSON: the proposal, its evidence and the verifier's numbers
  baseline REAL, candidate REAL,   -- the held-out score of the current policy and of the proposal
  verdict TEXT NOT NULL,           -- kept | reverted (the held-out verifier) | note (a prompt note: nothing to verify, changes nothing) 
  status TEXT NOT NULL,            -- awaiting_review | approved | rejected | reverted
  reviewed_by TEXT, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS invited_users (         -- accounts that used an invitation code (rhweb/invites.py)
  login TEXT PRIMARY KEY,                          -- GitHub login, lower case
  ts REAL NOT NULL
);
"""
JSON_COLS = {"data", "questions", "answers", "brief", "checks", "authors", "keywords", "metrics", "citations", "provenance", "ai",
             "decision", "author", "body", "mirror_state"}
# Columns added after the first release: (table, column, declaration). Added in place when missing, so a live database upgrades on open.
BLIND_VERSION = 2       # PRAGMA user_version once blind.migrate has run

ADDED_COLUMNS = [("papers", "round", "INTEGER"),       # the review round the paper is in (1, then 2 after a revision)
                 ("papers", "decision", "TEXT"),       # JSON: the latest decision ({"pending": true, ...} while a round is running)
                 ("papers", "score", "REAL"),          # the latest mean overall score of the panel
                 ("projects", "queued_at", "REAL"),    # when the run joined the line (epoch seconds); kept across restarts (rhweb/queue.py)
                 ("projects", "started_at", "REAL"),   # when it first got a place, this time in line (epoch seconds); a restart keeps it
                 ("access_requests", "status", "TEXT"),        # NULL or pending | sending | invited | redeemed (rhweb/invites.py)
                 ("access_requests", "approve_hash", "TEXT"),  # SHA-256 of the token in the owner's approval link
                 ("access_requests", "code_hash", "TEXT"),     # SHA-256 of the invitation code that was mailed
                 ("access_requests", "invited_ts", "REAL"),    # when the code was sent
                 ("access_requests", "redeemed_ts", "REAL"),   # when an account used it
                 ("access_requests", "acked_ts", "REAL"),      # when the confirmation of the request was mailed (once per address)
                 ("access_requests", "source", "TEXT"),        # the QR code or link the visitor arrived by (rhweb/track.py)
                 ("users", "source", "TEXT"),                  # the same, for an account, at its first sign-in
                 ("projects", "mirror_state", "TEXT"), # JSON {remote url: the commit the platform pushed there last} (rhweb/mirror.py)
                 ("ledger", "pool", "TEXT")]           # free | paid: which kind of credit the row moves (rhweb/billing.py); older rows have none
ADDED_COLUMNS.append(("users", "provider", "TEXT"))     # github (or none: every account made before Google sign-in) | google
ADDED_COLUMNS.append(("users", "ext_id", "TEXT"))       # the provider's own id for a Google account (its `sub`); never the email
ADDED_COLUMNS.append(("users", "token_expires", "REAL"))  # when the GitHub token runs out (epoch seconds; none: a token that lives until revoked)
ADDED_COLUMNS.append(("users", "refresh_enc", "TEXT"))    # encrypted GitHub refresh token, for an expiring token
ADDED_COLUMNS.append(("users", "plan", "TEXT"))         # basic (or none) | pro: what the account may run (rhweb/billing.py: PLANS)
ADDED_COLUMNS.append(("payments", "project_id", "TEXT"))    # the study a payment was made for, when it paid one study's cost
ADDED_COLUMNS.append(("ledger", "ref", "TEXT"))        # the payment a purchase row stands for ("stripe:<session id>"); unique, so one payment is counted once
ADDED_COLUMNS.append(("projects", "forked_from", "TEXT"))   # the library paper this study is a fork of (POST /api/papers/<id>/fork)
ADDED_COLUMNS.append(("papers", "former_owner", "TEXT"))    # a coded form of the deleted account a kept paper was by (rhweb/sindex.py)
ADDED_COLUMNS.append(("users", "research_consent", "INTEGER"))   # 1: the account lets the cross-study learner read its studies' swarm records (rhweb/god.py)
ADDED_COLUMNS.append(("projects", "explore", "TEXT"))   # how widely the study explores, the owner's choice: single | focused | balanced | wide (rhweb/swarm.py: LEVELS)


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class DB:
    def __init__(self, path: Path):
        self._scoped = threading.local()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        for table, column, decl in ADDED_COLUMNS:
            if column not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}:
                try:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                except sqlite3.OperationalError as e:      # two processes opening the database at once: the other one added it
                    if "duplicate column" not in str(e).lower():
                        raise
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ledger_ref ON ledger(ref) WHERE ref IS NOT NULL")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_ext ON users(provider, ext_id) WHERE ext_id IS NOT NULL")      # one row per Google account
        # Papers published before the venue had reviews carry status 'published'. They are submissions that no panel
        # has read yet: the same rows, now 'submitted' in round 1 with no reviews (shown as "Awaiting review").
        c.execute("UPDATE papers SET status='submitted' WHERE status='published'")
        c.execute("UPDATE papers SET round=1 WHERE round IS NULL")
        # Reviews are double blind and the pipeline is not named: rows stored before that rule are rewritten once
        # (rhweb/blind.py; idempotent, and cheap when there is nothing left to change).
        if c.execute("PRAGMA user_version").fetchone()[0] < BLIND_VERSION:
            try:
                c.execute("BEGIN IMMEDIATE")
                blind.migrate(c)
                c.execute(f"PRAGMA user_version={BLIND_VERSION}")
                c.execute("COMMIT")
            except sqlite3.OperationalError as e:   # another process is doing it (it will set the version); anything else is said
                if c.in_transaction:
                    c.execute("ROLLBACK")
                import logging
                logging.getLogger("rhweb.db").warning("blind migration not applied by this process: %s", e)

    @contextmanager
    def connection_scope(self):
        """Reuse one connection during a synchronous operation on this thread.

        This is not a transaction or a data cache: each query sees committed updates.
        Never hold this scope across an await. Nested scopes share the outer owner;
        that owner closes the connection and clears the thread state even on error.
        """
        if getattr(self._scoped, "connection", None) is not None:
            yield
            return
        with self.conn() as c:
            self._scoped.connection = c
            try:
                yield
            finally:
                del self._scoped.connection

    @contextmanager
    def conn(self):
        existing = getattr(self._scoped, "connection", None)
        if existing is not None:
            yield existing
            return
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        try:
            yield c
        finally:
            c.close()

    @staticmethod
    def _row(r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        for k in JSON_COLS & d.keys():
            if d[k] is not None:
                try:
                    d[k] = json.loads(d[k])
                except ValueError:
                    pass
        return d

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        with self.conn() as c:
            return self._row(c.execute(sql, args).fetchone())

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.conn() as c:
            return [self._row(r) for r in c.execute(sql, args).fetchall()]

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.conn() as c:
            cur = c.execute(sql, args)
            return cur.lastrowid or cur.rowcount

    def changed(self, sql: str, args: tuple = ()) -> int:
        """Run a statement and return how many rows it changed (for compare-and-set updates)."""
        with self.conn() as c:
            return c.execute(sql, args).rowcount

    # ---------------------------------------------------------------- projects
    def update_project(self, pid: str, **fields) -> None:
        if not fields:
            return
        fields["updated"] = now()
        sets, vals = [], []
        for k, v in fields.items():
            if k == "error" and isinstance(v, str):
                v = blind.scrub(v[:16000])
            elif k in ("questions", "brief") and v is not None:     # the pipeline's words for the owner: no self-identification, no host path
                v = blind.prose(v)
            elif k == "backend":
                v = blind.backend_tag(v)
            sets.append(f"{k}=?")
            vals.append(json.dumps(v) if k in JSON_COLS and v is not None else v)
        self.run(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", (*vals, pid))

    def project(self, pid: str) -> dict | None:
        return self.one("SELECT * FROM projects WHERE id=?", (pid,))

    def event(self, pid: str, kind: str, message: str, phase: str | None = None) -> None:
        self.run("INSERT INTO events(project_id, ts, phase, kind, message) VALUES (?,?,?,?,?)",
                 (pid, now(), phase, kind, blind.scrub(str(message)[:16000])[:4000]))       # the activity log never names a tool, a vendor or a host path

    def events(self, pid: str, after: int = 0, limit: int = 400) -> list[dict]:
        return self.all("SELECT id, ts, phase, kind, message FROM events WHERE project_id=? AND id>? ORDER BY id LIMIT ?",
                        (pid, after, limit))

    # ---------------------------------------------------------------- study chat
    def add_message(self, pid: str, role: str, text: str) -> None:
        if role != "user":                  # the assistant's words: no self-identification, no tool names
            text = blind.scrub_prose(str(text)[:32000])
        self.run("INSERT INTO messages(project_id, ts, role, text) VALUES (?,?,?,?)", (pid, now(), role, text[:8000]))

    def messages(self, pid: str, limit: int = 200) -> list[dict]:
        rows = self.all("SELECT id, ts, role, text FROM messages WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, limit))
        return rows[::-1]

    # ---------------------------------------------------------------- review record
    def add_review_row(self, paper_id: str, round: int, kind: str, author: dict | None, body: dict) -> int:
        return self.run("INSERT INTO reviews(paper_id, round, kind, author, body, created) VALUES (?,?,?,?,?,?)",
                        (paper_id, int(round), kind, json.dumps(author) if author is not None else None, json.dumps(body), now()))

    def review_rows(self, paper_id: str, round: int | None = None, kind: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM reviews WHERE paper_id=?", [paper_id]
        if round is not None:
            sql, args = sql + " AND round=?", args + [int(round)]
        if kind is not None:
            sql, args = sql + " AND kind=?", args + [kind]
        return self.all(sql + " ORDER BY id", tuple(args))

    def update_paper(self, paper_id: str, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = now()
        sets, vals = [], []
        for k, v in fields.items():
            sets.append(f"{k}=?")
            vals.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
        self.run(f"UPDATE papers SET {', '.join(sets)} WHERE id=?", (*vals, paper_id))

    # ---------------------------------------------------------------- paper ids
    def next_paper_id(self) -> str:
        yymm = time.strftime("%y%m", time.gmtime())
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT n FROM paper_seq WHERE yymm=?", (yymm,)).fetchone()
            n = (row["n"] if row else 0) + 1
            c.execute("INSERT INTO paper_seq(yymm, n) VALUES (?,?) ON CONFLICT(yymm) DO UPDATE SET n=excluded.n", (yymm, n))
            c.execute("COMMIT")
        return f"lib-{yymm}-{n:05d}"       # deliberately not the arXiv shape (YYMM.NNNNN): tools and readers must never confuse the two
