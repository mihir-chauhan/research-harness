# Research agents in the container

How studies, revisions and review rounds run with no Mac: one container holds the site and the runs
(`Dockerfile.agents`), and each run is a Unix user of its own. docs/CLOUD.md describes the site-only image
this one replaces.

## Shape

```
visitor -> Cloudflare -> tunnel -> container (root)
                                   ├─ rhweb on 127.0.0.1:8787            the site, the queue, the checks
                                   ├─ study 200017: claude -p ...        ─┐ each one a user id of its own:
                                   ├─ study 200018: rh paper build       ─┤ no signal, file, or environment
                                   └─ reviewer 200019: codex exec ...    ─┘ of another, or of the platform
                                   disk /data: platform.db, library/, workspaces/, agent-auth/, jail/
```

- **Image.** `Dockerfile.agents`: the site, the `claude` and `codex` CLIs as published, tectonic with the usual
  LaTeX files already fetched, and the experiment interpreter `/opt/sci` (`deploy/requirements-sci.txt`, the
  packages the Mac's environment had).
- **Queue.** The one the platform always had: studies wait as `queued` rows in SQLite on the disk, `RH_MAX_JOBS`
  run at once, review rounds have their own slots (`RH_MAX_REVIEWS`), and a restart resumes what was running
  (docs/ARCHITECTURE.md rows 12, 18). Site and runs are one service because a Render disk attaches to one
  service. "What changes at scale" below is the split.

## The guard (`rhweb/agent/jail.py`)

macOS has `sandbox-exec`. A managed container has no namespaces to give, so the boundary is the Unix user.
Every command that is model-written or reads model-written files goes through the launcher:

| What runs | As |
|---|---|
| the study agent, its revision, the owner's chat about a study | the study's user (the id that owns its workspace, kept for life) |
| `rh` calls, the paper build, every `git` call in a study's directory | the same user, with none of the server's secrets in its environment |
| a run executed again by the platform | a new user, on a copy |
| each reviewer and the chair | a new user each; the submission is root's and read-only to them |
| `git push` and `git ls-remote` | the platform (root), from a bare repository of its own under `<data>/push/`. The study's user packs HEAD into a bundle, the platform reads the bundle. The study's `.git/config` is never read by a process that is root or carries a token |

The launcher hands the directories to the user without following links, makes a private home, sets limits,
drops groups and capabilities, sets no_new_privs, and on exit kills whatever still runs under the id. Render
gives root no CAP_KILL, so signals go through a helper that takes the study's id as its effective id only: it
may signal the study, and the study may not signal it. A stop request is passed on, and three seconds later
everything left is killed.

If the jail is off on such a host (`RH_JAIL=0`, or the self-check failed) every row of this table is refused,
unless `RH_ALLOW_UNGUARDED=1` says the container itself is the boundary.

| Limit | Default | Setting |
|---|---|---|
| processes per study | 512 | `RH_JAIL_NPROC` |
| memory per study (polled every 2 s; the whole jail is stopped) | 3072 MB | `RH_JAIL_MEM_MB` |
| disk per study (workspace + home, polled every 30 s) | 4096 MB | `RH_JAIL_DISK_MB` |
| largest file | 4096 MB | `RH_JAIL_FILE_MB` |
| priority | nice 5 | `RH_JAIL_NICE` |
| wall time | none for a study run; none for a review unless set | `RH_REVIEW_TIMEOUT` (`RH_JOB_TIMEOUT` is retired) |

When the server starts with a model backend it runs `jail.selfcheck()`: two jails, and one tries to signal,
read, list and inspect the other and the platform, including every path in `security.protected_paths`. If any
attempt succeeds the jail is switched off together with `RH_ALLOW_UNGUARDED`, so studies are refused with a
reason and the site stays up. `rhweb agents check` prints the same list.

On Render (tried 2026-10-10 with `deploy/hostcheck.sh` as the start command of a free service): root, the
self-check passes, the full image builds, a paper builds as a study's user, and user namespaces are available.

Prompts are sent on the CLI's input in the container, not as arguments: every user can list every process's
arguments, and a prompt holds a person's idea.

## The two logins

`RH_MODEL_AUTH` chooses. Either way the login reaches only the model CLI's own process: `rh`, paper builds
and re-executed runs get none (`_claude_env(model=False)`).

| | `subscription` (default) | `api` |
|---|---|---|
| Claude | `CLAUDE_CODE_OAUTH_TOKEN`, printed by `claude setup-token` on any machine with a browser; lasts a year; no refresh | `ANTHROPIC_API_KEY` |
| Codex | `<data>/agent-auth/codex/auth.json`, made by `rhweb agents codex-login` in the container's shell (device code), or seeded once from `CODEX_AUTH_JSON`; each reviewer gets a copy, a renewed copy is taken back | `CODEX_API_KEY` |
| Re-login | Claude: new token, set the variable, restart. Codex: run the command again | rotate the key |
| Limits | the plan's 5-hour and weekly limits, shared by every user of the site | per-key spend limits at the provider |

`rhweb agents` shows which are present. **Read "Terms" before using `subscription` for anyone but the owner.**

Keeping the login from the code the model writes:

- the CLIs are mode 0711 (run, not read). A process started from a file its user cannot read is closed to
  that user by the kernel: no `/proc/<pid>/environ`, no ptrace. Tested with a stand-in (tests/test_jail.py).
- `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` when `RH_CLAUDE_ENV_SCRUB=1`: Claude Code then strips credentials from
  the commands it starts. Off by default: on Linux it also turns on Claude Code's own sandbox, which needs
  user namespaces the container may not have. Without it the commands the agent starts inherit the login.
- Codex's login is a file its own commands can read. `RH_CODEX_SANDBOX=jail` (the image's default) runs codex
  without its own sandbox, because that sandbox needs user namespaces too.

So with either mode, **a study that sets out to steal the model login can, unless the scrub is on and works on
the host.** The fix that does not depend on the host is a small proxy outside the jails that adds the key to
requests (`ANTHROPIC_BASE_URL`), with `api` mode; it is not built.

## Terms

Anthropic, https://code.claude.com/docs/en/legal-and-compliance (read 2026-10-10): "Anthropic does not permit
third-party developers to offer Claude.ai login into their own applications, or to route requests through
Free, Pro, or Max plan credentials on behalf of their users." OpenAI's terms: "You may not share your account
credentials or make your account available to anyone else", and its Codex guide calls an API key "the right
way to authenticate automation". `subscription` mode is therefore for the owner's own studies. For other
people's studies use `api`.

## Quotas for a trial

`RH_ALLOWED_USERS` (who may start studies), `RH_MAX_JOBS` and `RH_MAX_REVIEWS` (how many run at once),
`RH_DAILY_STUDIES`, `RH_DAILY_REVISIONS`, `RH_DAILY_CHATS`, `RH_MAX_ACTIVE_STUDIES` (per account),
`RH_SIGNUP_CREDITS` (what a new account can spend). docs/SECURITY.md lists the defaults.

## Not confined

- **Shared places.** `/tmp` and `/dev/shm` are common to all studies (each study's `TMPDIR` is its own home; a
  file written to `/tmp` by full path with open permissions can be read by another study).
- **Codex's kept login** (subscription mode) is replaced by a renewed copy a reviewer's jail hands back when
  it is the same account with a later refresh time; a reviewer could hand back a broken one and sign the seat out.
- **Network.** A study can reach the internet and the site's own port on loopback, where the server trusts
  forwarding headers (rate limits can be dodged from inside). A Unix socket for the server would close that.
- **Memory** is a poll, not a hard limit; **CPU** is shared (priority only).
- **The platform is root** and works on study files itself. Its writes into a study's directory (the brief,
  the check reports, the review files, the PDF it moves aside, the re-run copy) are made with the study's
  own file permissions (`jail.as_owner`, the kernel's per-thread filesystem id), so a link a study plants
  cannot aim a write at a platform file. Its reads are not all covered: what is published or served goes
  through `security.inside` (a real file inside the workspace), but several checks read by plain path as
  root, and a link there can make the platform read another file. What comes back to the study is mostly a
  parse error or the tail of a message; a link to another study's well-formed run registry would come back
  as numbers in the check report. `pdfinfo` and `pdftotext` read a study's PDF as root.
- **One kernel.** A kernel bug is an escape. A VM per run is the answer (below).

## What changes at scale

One container is right while a handful of studies run at once. Past that: Postgres for the tables, object
storage for the library, the site as its own service, and each run in a short-lived VM (Render one-off jobs
cannot mount the disk; Fly Machines, Modal and E2B give a VM per run). `guard_for` and `jail_for` are the two
places a run is wrapped.

## Try it

```
docker build -f Dockerfile.agents -t stemma-agents .          # add --build-arg SCI_REQUIREMENTS=deploy/requirements-sci-min.txt --build-arg SCI_TORCH=0 for a quick one
docker run --rm stemma-agents python -m rhweb.agent.jail --selfcheck
c=$(docker create --cap-drop=KILL stemma-agents sh -c "uv pip install -q --python /app/.venv/bin/python pytest httpx; cd /app && pytest tests/test_jail.py")
docker cp tests $c:/app/tests && docker start -a $c; docker rm $c            # the image leaves the tests out; --cap-drop=KILL is what Render gives
docker run --rm -e RH_NO_TUNNEL=1 -e RH_AGENT=mock -p 8787:8787 -v stemma-data:/data stemma-agents
```

## Settings that are secrets

`render.agents.yaml` names them with `sync: false` and holds no value. They are put on the service from the
owner's own file, which is outside the repository; only names are printed:

```
python deploy/render_env.py <the owner's env file> stemma-web RH_GITHUB_CLIENT_ID RH_GITHUB_CLIENT_SECRET --apply
```

`RH_GITHUB_CLIENT_SECRET` and every other secret of the server are removed from the environment of anything
that runs for a study (`_claude_env`).

## Moving the data directory

`projects.workspace` is an absolute path. After copying the Mac's data directory to `/data`:
`python /app/deploy/rehome.py /data/platform.db <the old data directory> /data --apply`, with the server stopped.

## What this changes on the Mac

Nothing in how commands are built. Three small things: subprocesses that are not the model CLI no longer get
`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_AUTH_*`; the platform's git calls pass `-c safe.directory=* -c http.proxy=
-c http.sslVerify=true` (a proxy set in git's config is no longer used for pushes); and `logs/`, `agent-auth/`
and `jail/` under the data directory join the files sandbox-exec refuses to agents.
