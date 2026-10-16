# The run queue

What happens between "I answered the questions" and "the paper is ready", and what keeps a study from being
lost on the way. Code: `rhweb/queue.py` (the line in memory), `rhweb/pgqueue.py` (the line in Postgres),
`rhweb/pipeline.py` (`Runner`), `rhweb/notify.py` (the mail at the end). Runs on another machine: docs/EXECUTOR.md.

## A study's life

```
seed -> questions -> answers ──► queued ──► running ──► done | failed
        (model call,            (a row,     (one of      (mail to the owner,
         bounded)                durable)    RH_MAX_JOBS)  result kept on the study page)
```

1. The person types an idea. The questions are written by a model call. At most `RH_MAX_INTAKE` of those
   run at once; the rest wait their turn. A restart starts them again from the stored idea.
2. The person answers. The brief is written, and with it the real estimate, in credits. The page puts it to them:
   "The estimated cost is N credits. We'll place a hold on your credits and return any that go unused."
   Confirm / Cancel. **Nothing is held and nothing joins the line before Confirm**; Cancel leaves the credits
   untouched and the study waiting, with its brief, to be started (or changed) later. `POST /api/projects/<id>/start`
   must carry `confirm_credits`, the number confirmed, and it must be the estimate as it stands (a brief rewritten
   in another tab has a new one): otherwise 409 and nothing is held. On Confirm the estimate is held and the
   study joins the line **in the same request**: closing the page, losing the connection or switching the phone
   off changes nothing from then on.
   (`RH_AUTO_START=1`, which put a study in line with its answers and held its estimate when its turn came, was
   retired on Oct 15 2026 and is ignored. Studies that joined the line that way before then keep their place:
   their brief and hold are made when their turn comes, as their owners were told.)
3. The study waits. Its page, and `GET /api/queue/<id>`, say "Number 7 in line".
4. A place comes free. The study runs.
5. It ends. The result stays on the study page for as long as the account exists. If mail is configured
   (docs/DEPLOY.md, "Invitations") and the account has an address, one mail says how it ended.

## Order

`RH_QUEUE_ORDER=fifo` (the default): first come, first served, by the time the answers arrived. One account
that queues ten studies holds ten places in the line; `RH_MAX_ACTIVE_STUDIES` and `RH_DAILY_STUDIES` are what
keep one person from doing that.

`RH_QUEUE_ORDER=fair` is the earlier rule (accounts take turns). In-memory line only.

`RH_MAX_RUNS_PER_USER` (0: off) caps how many places one account's runs may hold at once. When it is set, a
run can be passed over while its account is at the cap; with 0 nothing is ever passed over.

A run that was going when the server stopped goes back to the head of the line: it keeps the time it first
joined.

## Where the line lives

| | `RH_QUEUE_URL` empty | `RH_QUEUE_URL=postgresql://...` |
|---|---|---|
| The line | memory, rebuilt on start from `projects.queued_at` in the site's database on the disk | table `rh_jobs` in Postgres |
| Survives a restart | yes (the disk) | yes |
| Survives losing the disk's last minutes | no | the line does; a study's files do not |
| Handing out a place | a lock in the process | one transaction under an advisory lock |
| More than one server on one line | no | the places are counted across servers (see "A second executor") |

`rh_jobs`: one row per attempt. `state` is `queued`, `running`, `done` or `cancelled`; `outcome` says how it
left (`finished`, `stopped`, `timeout`, `replaced`, `orphaned`); `recovered` counts the times a restart put
it back in line; `worker` and `heartbeat` say which server holds its place and when it last said so.
`RH_QUEUE_SITE` names the deployment, so staging and production can share one database.

Postgres being away does not lose a study and does not stop the site: the study is `queued` in the site's
own database as always, it is written to Postgres when that answers again, and no place is handed out in
between. The server's log says so once a minute.

The Postgres line needs the driver (`pip install "research-harness[queue]"`); the images do not carry it by
default. As deployed today the line is the one on the site's disk.

## How many at once

`RH_MAX_JOBS` studies and revisions run at once, each as its own process tree under its own Unix user
(docs/AGENTS_CLOUD.md). `RH_MAX_REVIEWS` review rounds run beside them, `RH_MAX_INTAKE` question/brief calls.
Changing the number is a change of the setting and a restart; the line is untouched by it.

Per run: no time limit (`RH_JOB_TIMEOUT` is retired; a run ends when it finishes, fails or is stopped), `RH_JAIL_MEM_MB` (the run is stopped above it),
`RH_JAIL_NPROC`, `RH_JAIL_DISK_MB`, `RH_JAIL_NICE` and `RH_RUN_THREADS` (threads a numeric library may use).
Where the host hands over a control group (`RH_CGROUP_ROOT`; a server of your own, not Render) the kernel
enforces CPU and memory instead (`RH_RUN_CPUS`, `RH_RUN_MEMORY_MB`).

What every run used is stored with its result (`checks.usage`: seconds, and CPU seconds and peak memory where
the run was measured: the kernel's count under a control group, otherwise samples taken every 2 s by
`rhweb/agent/usage.py`). `GET /api/queue` shows the average of the last runs, so the number of places can
follow measurements.

`RH_MAX_QUEUE` (200) is the longest the line gets; a start beyond it is refused with a message and nothing
is charged. `RH_QUEUE_TIMEOUT` (24 h) fails a run that never got a place, uncharged.

## Endpoints

| | Who | Answer |
|---|---|---|
| `GET /api/queue` | anyone | `{"running", "waiting", "capacity", "order", "store"}`, and once runs have finished `avg_run_minutes`, `avg_peak_memory_mb`, `max_peak_memory_mb`, `avg_cpu_minutes`. With an executor: `"machine": "ready"` or `"away"` |
| `GET /api/queue/<study id>` | the study's owner | `{"status", "queued_at", "started_at", "running", "waiting", "capacity"}`, and while it waits `position`, `ahead`, `eta_minutes` |
| `GET /api/projects/<study id>` | the study's owner | the whole study; `queue` is in it while it waits |
| `GET /healthz` | anyone | `{"ok": true}` and nothing else, as before |

`eta_minutes` is the position divided by the number of places, times the average of recent runs; absent until
a run has finished. It is an estimate: runs end in an order nobody knows.

## Failure and retry

| What happens | What the queue does |
|---|---|
| The browser closes | Nothing. |
| The server restarts for a deploy | It stops the agents, leaves their runs `queued`, and on start puts every `queued` / `running` study back: the ones that were going first, then the line in order. The harness state in the study's folder is resumable, so a run continues from its last finished stage. |
| The server is killed (out of memory, the host) | The same, found on the next start. |
| It is killed while a new study's folder is being made | The folder is marked as being made until its first commit; a marked folder is removed and made again. A folder without the mark is never removed. |
| A run was interrupted three times | It fails with that message, uncharged, so a run that kills the server cannot do it forever. |
| The agent fails or times out | The study is `failed` with the reason; the person can run it again (a new place at the end of the line). |
| A study goes over its memory | That study is stopped and fails; the others and the site keep going. |
| Postgres is away | See above. |

## Load test

`loadtest/queue_load.py` starts a server of its own with the demo backend, signs in 25 accounts, has all of
them submit an idea and answer the questions at the same moment, drops every connection, and then checks:
all 25 finished, never more than `--jobs` at once, nobody started before someone who queued earlier, and
(`--kill`) the same after a `kill -9` of the server in the middle. `--pg` runs it on the Postgres line,
`--executor` with the studies on a separate executor process.

## Where the runs happen

On this server (`RH_EXECUTOR=local`), or on another machine that calls this one for its work
(`RH_EXECUTOR=remote`, docs/EXECUTOR.md). The line is the same either way: a study gets its place here, and
only then is its work handed over.
