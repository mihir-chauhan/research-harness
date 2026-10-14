# The executor: model work on another machine

The site (accounts, queue, library) can run on one host and everything that needs a model CLI or runs
model-written code on another. The second machine is the executor. Code: `rhweb/remote.py` (the site's
half), `rhweb/remote_backend.py` (what the runner calls), `rhweb/executor.py` (the executor),
`deploy/box/` (setting a rented server up). The queue itself is docs/QUEUE.md.

## Shape

```
person -> Cloudflare -> site (Render)                       executor (a rented box)
                        accounts, sessions, GitHub tokens   Claude and Codex logins
                        the queue, the library              studies in flight, each a Unix user
                        /internal/executor/*   <─────────── HTTPS, always started by the executor
```

- The executor calls the site. The site never calls the executor, so the box publishes no port, needs no
  name and can sit behind a firewall that refuses every inbound connection.
- The queue stays where it was: the site's database. A study gets its place from the site
  (`RH_MAX_JOBS` there), and only then does its work become a job an executor can take. First come, first
  served is decided in one place.
- The executor holds no account, no GitHub token and no key of the site. The site holds no model login and,
  with `RH_EXECUTOR=remote`, refuses to run model-written commands itself.

## What moves

| Work | Job kind | Goes out | Comes back |
|---|---|---|---|
| The questions for a new idea | `clarify` | the idea | the questions |
| The brief | `brief` | idea, answers | the brief |
| A question to the study assistant | `chat` | the study's folder (read), the conversation | the answer |
| A study | `run` | the brief; the folder when there is one (run again) | the folder, the agent's result, the platform's checks |
| A revision | `revise` | the folder, the direction, the reviews | the same |
| The checks at publication | `verify` | the folder | the folder (built paper), the checks |
| One reviewer's review, the meta-review | `review`, `meta_review` | the read-only copy of the submission, the study's input data | the review |

A new study's folder is made on the executor (that is where the experiment interpreter is). After a run the
site takes the folder, writes its check report into it, commits, and mirrors it to the person's GitHub
repository: the push still happens from the site, with the person's token, which never leaves it. While a
run is on the executor the repository on GitHub gets no stage-by-stage pushes; it gets the whole history when
the run ends.

## The addresses (`/internal/executor/`, site side)

Every request carries `Authorization: Bearer <token>`. Without a configured token, or with a wrong one,
every address answers 404, as if it did not exist.

| | |
|---|---|
| `POST claim` `{executor, kinds, wait}` | the oldest waiting job of those kinds (`{id, kind, args, has_folder, attempt, lease}`), or 204 after `wait` seconds |
| `GET jobs/<id>/folder?lease=` | the job's folder (`.tar.gz`) |
| `POST jobs/<id>/beat` `{executor, lease, events}` | "still on it", with progress lines; answers `{cancel}`. 410: the job is no longer yours, stop |
| `PUT jobs/<id>/folder?lease=` | the folder on its way back |
| `POST jobs/<id>/release` `{executor, lease}` | the job goes back in line untouched (the machine is stopping) |
| `POST jobs/<id>/done` `{executor, lease, ok, result, error}` | the end |
| `POST model-status` `{executor, status}` | which model login the executor uses and what its fallback keys cost, for the admin dashboard (docs/MODEL_FALLBACK.md) |

Every taking of a job has a lease of its own. A worker whose lease is no longer the job's (the site heard nothing
from it for 90 s and gave the job out again, to another machine or to the same one) gets 410 on everything and
stops; the executor never has two workers in one study's folder.

## Trust

- **The token.** 32 characters or more (`python -c "import secrets; print(secrets.token_urlsafe(48))"`).
  The executor has it (`RH_EXECUTOR_TOKEN`); the site needs only its SHA-256 (`RH_EXECUTOR_TOKEN_SHA256`)
  and compares in constant time. Whoever has the token can take jobs (and so read the ideas and study
  folders in them) and send results; it gives no way into accounts or the library. To rotate: new token on
  the box, new hash on the site, restart both.
- **A second lock.** A Cloudflare rule that lets `/internal/*` through only from the box's address keeps a
  leaked token from being used elsewhere.
- **What comes back was written by a model.** The folder is unpacked as data: a member with an absolute
  path, a path that climbs out, a link that points out, a device, or any `.git` entry fails the whole
  unpack and the job. The study's history comes as a git bundle and is fetched into a repository the site
  made itself; the site never runs git in a repository whose configuration or hooks came from outside.
  Results are JSON and go through the same normalising code as a local backend's.
- **Size.** `RH_REMOTE_MAX_MB` (2048) bounds a folder in either direction: the upload as it arrives, and what it
  unpacks to (counted member by member before anything is written past the limit).
- **The site's copy survives a bad hand-over.** A history that cannot be read, a full disk or git not answering
  leaves the study's folder and its repository on the site exactly as they were.

## When things go wrong

| | |
|---|---|
| No executor is connected | Jobs wait. The study's log says it is waiting for a machine; `GET /api/queue` shows `"machine": "away"`. Nothing fails for that reason alone. |
| The executor dies in the middle | It stops sending heartbeats. After 90 s the job is `queued` again and the next executor (or the same one, back up) takes it; a study continues in the folder the executor still has, from its last finished stage. Three losses and the job fails, uncharged. |
| The site restarts | The executor keeps working: when the site starts it counts every lease from that moment, so its own absence is not taken for the executors' silence. The site's runner, back up, asks for the same work by its key (`run:<study>`) and gets the job that is already going or already done. Short jobs (questions, brief, chat) are asked for again. |
| A person presses Stop | The flag reaches the executor with its next heartbeat (10 s at most), the agent is stopped, the job ends `cancelled`. |
| The executor is stopped for an update | Jobs it had just been handed are given back at once; the ones in flight are stopped and taken again after the lease, and continue in their folders. |
| Questions or a brief wait and no executor comes | After 15 minutes the person is told no machine took it, and can try again. A study in line simply waits. |
| The site cannot be reached | The executor retries the heartbeat, the folder and the result with growing pauses; the lease on the site runs out meanwhile if it lasts longer than 90 s, and the job is redone. |

**What a person pays for.** The clock of a run starts when an executor takes it, not when it gets its place in the
line: waiting for a machine costs nothing, and a run no machine ever took is charged nothing. If an executor is
lost mid-run, the count starts again with the taking that lasts.

## Limits on the executor

A box of your own can hand the container a control group, so the kernel enforces what a managed container
host only lets us poll: `RH_RUN_CPUS` (2), `RH_RUN_MEMORY_MB` (1536), `RH_RUN_PIDS` (512) per run, with
`RH_RUN_LIMITS=require` refusing to run without them. Each run is also its own Unix user
(docs/AGENTS_CLOUD.md). `RH_MAX_JOBS`, `RH_MAX_REVIEWS` and `RH_MAX_INTAKE` are how many of each kind the
executor takes at once; the site's `RH_MAX_JOBS` is how many places the queue hands out. Keep the two equal.

## The logins

Both are made by the owner, on the box, once, and are kept on the box's disk (the volume `stemma-exec-data`,
folder `agent-auth/`, readable by root only). They survive restarts, rebuilds of the image and updates.

```
docker exec -it stemma-executor rhweb agents claude-login     # prints a link; open it, sign in, paste the code back
docker exec -it stemma-executor rhweb agents codex-login      # prints a link and a code
docker exec stemma-executor rhweb agents                      # shows what is signed in; never prints a token
```

Claude's login is a token that lasts a year (`claude setup-token`), stored in `agent-auth/claude/oauth_token`.
Codex's is its own `auth.json`, renewed by the CLI. With `RH_MODEL_AUTH=api` the provider keys in
`executor.env` are used instead and no login is needed. docs/AGENTS_CLOUD.md, "Terms": a subscription login
is for the owner's own studies.

## Setting a box up

`deploy/box/setup.sh` (once, as root): key-only SSH, `ufw` with every inbound port closed except SSH,
automatic security updates, Docker. `deploy/box/up.sh` builds the image and starts the executor's container;
run it again to update. Settings: `/opt/stemma/executor.env` (`deploy/box/executor.env.example` lists the names).

On the site: `RH_EXECUTOR=remote` and `RH_EXECUTOR_TOKEN_SHA256=<hash>`.

## Checks before real studies run there

1. `stat -fc %T /sys/fs/cgroup` says `cgroup2fs`; the executor's log line says `per-run limits: ... (control groups under ...)`.
2. `docker exec stemma-executor python -m rhweb.agent.jail --selfcheck`: every check passes (one study cannot read, signal or inspect another, or the platform).
3. `docker exec stemma-executor pytest tests/test_queue.py -k kernel` in a copy with the tests: a process over its memory cap is killed and its neighbour is not; CPU holds at its cap; a fork bomb stops at the process cap.
4. From inside a run: `curl -m 3 http://169.254.169.254/` and the box's own SSH port must not answer.
5. `loadtest/queue_load.py --executor` on the box: 25 demo studies through a site and an executor it starts itself, `RH_MAX_JOBS` at a time, in order.
6. One real study on the owner's login; read "Resources this run used" in its log and set the caps from it.
