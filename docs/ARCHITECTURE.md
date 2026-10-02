# Architecture

```
browser ──HTTPS──▶ rhweb (FastAPI, one process)
                    ├─ pages: prompt box, study page, library, paper, credits, registry
                    ├─ public read-only API + llms.txt / sitemap / feeds / JSON-LD
                    ├─ SQLite: users, projects, events, ledger, papers
                    └─ Runner (background threads)
                         ├─ backend.clarify / backend.brief        (short model calls)
                         └─ run: GitHub repo ─▶ workspace (standalone rh project) ─▶ backend.run
                                   │                                         │
                                   │  push after every finished phase        ▼
                                   ▼                              `rh` CLI: runs registry, tables,
                              user's repository                   figures, citations, paper build
                         then verify_workspace ─▶ done ─▶ Publish ─▶ library/<id>/ + papers row
```

- `rh/` is the harness: project state machine, append-only run registry, statistics, tables,
  figures, literature search, citation verification, paper build, readiness check, knowledge registry.
- `rhweb/` is the platform. It never writes a result itself: it starts the agent in a workspace,
  watches `state.json`, pushes commits, and at the end runs its own verification.
- An agent backend is the only component that needs a model. `claude` runs headless Claude Code
  with `rhweb/agent/prompts/quick_study.md`; `mock` runs a fixed numpy experiment through the same
  plumbing (tests, demos).

## Project lifecycle (state x event)

Source: `rhweb/pipeline.py` (`Runner`), `rhweb/app.py` (routes). Every (state, event) pair not
listed is refused with HTTP 409 or ignored; nothing changes.

| # | State | Event | Guard | Next state | What happens |
|---|---|---|---|---|---|
| 1 | no project | seed submitted | signed in, allowed to run, seed >= 12 chars | clarifying | project row created; `backend.clarify` starts in the background |
| 2 | no project | seed submitted | not signed in | no project | seed kept in the session; redirect to sign-in; row 1 runs right after sign-in |
| 3 | no project | seed submitted | signed in, not on the allow-list | no project | 403 "invite-only"; library and registry stay readable |
| 4 | clarifying | questions returned | - | awaiting_answers | 3-5 questions stored and shown |
| 5 | clarifying | model error | - | failed | error shown; user starts again from the home page |
| 6 | clarifying or briefing | server restart | - | failed | "interrupted, start again" (no compute was held) |
| 7 | awaiting_answers | answers sent | - | briefing | answers stored (known question ids only); `backend.brief` starts |
| 8 | briefing | brief returned | - | awaiting_approval | brief stored; credit estimate computed |
| 9 | briefing | model error | - | failed | error shown |
| 10 | awaiting_approval | approve | balance >= estimate | queued | estimate held on the ledger |
| 11 | awaiting_approval | approve | balance < estimate | awaiting_approval | 402 "add credits"; nothing held |
| 12 | queued | worker slot free | not cancelled | running | GitHub repo created (private), workspace scaffolded, first commit pushed, agent started |
| 13 | queued | stop | - | cancelled | hold released |
| 14 | running | agent finished | platform checks pass | done | verification report committed and pushed; hold released, usage charged |
| 15 | running | agent finished | platform checks fail | failed | reasons stored and shown; usage charged; paper cannot be published |
| 16 | running | agent error, timeout, or GitHub error | - | failed | agent process group killed on timeout; usage charged |
| 17 | running | stop | - | cancelled | agent process group killed; usage charged |
| 18 | queued or running | server restart | attempts < 2 | queued | run resumes in the same workspace from the first unfinished phase |
| 19 | queued or running | server restart | attempts >= 2 | failed | hold released |
| 20 | failed or cancelled | run again | has a brief, balance >= estimate | queued | new hold; the existing workspace and repository are reused |
| 21 | done | publish | re-verification passes | published | paper id assigned; PDF, full text, source snapshot and metadata copied to the library; repo made public if asked |
| 22 | done | publish | re-verification fails | done | 422 with the reasons; nothing published |
| 23 | published | publish | - | published | same paper id returned (idempotent; a lock prevents double publication) |

Platform checks (rows 14, 15, 21, 22): `paper/main.pdf` exists; at least two systems have runs in
the `main` group; every cited reference is verified against arXiv, Crossref, DataCite or OpenAlex; `rh check` prints
READY (three or more seeds for the method and each baseline, no placeholder text, every `\input`
and `\cite` resolves).

![Project lifecycle](lifecycle.png)
