# Paid GPU studies and the Pro plan: design and runbook

Code: `rhweb/gpu.py` (jobs, providers, reaper), `rhweb/compute.py` (who may), `rhweb/billing.py` (rates, `entitlement`,
`Ledger.move_hold`, the Pro subscription in `StripeCheckout`), `rh/gpuexec.py` (the study's side), routes in `rhweb/app.py`.
Tests: `tests/test_gpu_pro.py`.

## Who may run a GPU study

`billing.entitlement(db, user)`: `pro` (the plan), `paid` (the account has a `purchase`, `grant_paid` or `subscription`
ledger row: money really came in), else `basic`. The no-card test top-up (`purchase_test`) does not count. A GPU study
starts only when `RH_STUDY_CLASSES` includes `gpu`, the account is `pro` or `paid`, and a GPU host is connected
(`RH_GPU_BACKEND` names a provider whose keys are present). It is checked on the server three times: at the start
(`Pipeline._hold`, 409 with "GPU studies are for paying accounts..."), for the payment button (`study_charge`), and at
every GPU job (`GpuJobs.run`, 403). A free account sees the paywall in the study chat: "Add credits", "Pay $X for this
study" and "Go Pro"; paying for the study buys paid credits, which makes the account a paying one.

GPU holds and charges come from the **paid pool only**: free credits never rent a GPU.

## What happens when a GPU study runs an experiment

1. The run's agent environment gets `RH_GPU_URL`, `RH_GPU_PROJECT`, `RH_GPU_TICKET` (HMAC of the study id with the
   server's token key: good for that study only) and `RH_GPU_TIER` (`Pipeline._gpu_env`; only for a GPU study, only
   while a host is connected).
2. The agent's `rh run -- <cmd>` sees them and runs `python -m rh.gpuexec -- <cmd>` instead: the study folder (no .git,
   virtualenvs, caches, files over 50 MB) goes to `POST /api/gpu/run`.
3. The server checks the ticket, that the study is running, the account's entitlement and the caps, then
   `Ledger.move_hold` moves the job's hold from the study's confirmed hold (then the paid balance) to `gpu:<job>`:
   the money is held once, not twice.
4. The provider starts a box with `timeout = how long the hold buys` (at most `RH_GPU_MAX_SECONDS`). The box dies at the
   provider at that time even if this server is gone.
5. Output lines stream back as NDJSON and are printed in the run's log; at the end `outputs/` and the metrics file come
   back into the study folder, so `rh run` records the run as usual.
6. The box is torn down in a `finally` (3 tries; then the reaper), and the job is settled once:
   `ceil(GPU-seconds x rate / 3600)` credits, never more than its hold, the rest released.
7. Stop on the study (`Runner.cancel`) marks its jobs cancelled; their loops tear down within 2 s.

The study's own charge (agent tokens + its CPU time) no longer bills GPU rates for the whole run: GPU time is billed by
the jobs.

## Money safety

| Guard | Default | Setting |
|---|---|---|
| GPU price = provider cost x margin, never below cost | 1.4 | `RH_GPU_MARGIN` |
| Per-job cap (the job's hold; the job is stopped when it is used up) | 5000 credits ($50) | `RH_GPU_JOB_CAP` |
| Per-account GPU spend per UTC day | 20000 credits ($200) | `RH_GPU_USER_DAILY_CAP` |
| Longest job (also the provider's own kill timer) | 4 h | `RH_GPU_MAX_SECONDS` |
| GPUs at once per account (Pro: x2) | 1 | `RH_GPU_MAX_PER_USER` |
| GPUs at once on the site | 4 | `RH_GPU_MAX_TOTAL` |
| Orphan reaper (at start, then every 60 s) | on | - |
| Idempotent billing | `gpu:<job>` hold key + `settled` flag; a repeated request (`idem`) returns the first job | - |
| Spend limit at the provider | **set it in Modal's dashboard** (Workspace settings > Usage limits) | - |

Rates today (Modal list prices read 2026-10-12 plus ~$0.15/h CPU+memory, x1.4): T4 104, L4 133, A100-80GB 371,
H100 574 credits per hour. Check Modal's pricing page before going live and edit `billing.GPU_USD_PER_HOUR`.

## Why Modal

| | Modal | RunPod | Lambda |
|---|---|---|---|
| Billing | per second | per second (pods) | per minute |
| L4 / A100 / H100 $/h | 0.80 / 2.50 / 3.95 (+CPU/mem) | 0.44 / 1.19 / 1.99 community, 0.49 / 1.59 / 2.89 secure | none / 1.99 / 3.99 |
| Run untrusted code | documented Sandbox (gVisor) | a pod (VM-like), you secure it | whole VM |
| Server-side kill timer | yes (`timeout`) | no (needs our own) | no |
| Log streaming / file in-out via API | yes (exec stdin/stdout) | no (ssh or our own agent) | ssh |
| List boxes by tag (reaper) | yes | yes (name) | yes |
| Free credit | $30 a month | none | none |

Modal costs more per hour, but its API fits this exactly and its kill timer is what makes a dead server unable to run up
a bill. RunPod secure cloud is the cheaper second backend to add later (`Provider` is the interface; ~150 lines).

## The Pro plan

$20 a month (`RH_PRO_PRICE_CENTS`), 2000 paid credits per paid invoice (`RH_PRO_MONTHLY_CREDITS`), two GPU jobs at
once. Bought with Stripe Checkout in subscription mode, price sent inline: **no product or price to create in Stripe**.
`POST /api/plan/pro` -> Stripe page. Webhooks (signature-checked, each event once, each invoice once by ledger ref
`stripe:inv:<id>`):

| Event | Effect |
|---|---|
| `checkout.session.completed` (mode subscription) | the subscription is noted (not yet the plan) |
| `customer.subscription.created` / `.updated` | plan = Pro while status is active, trialing or past_due; cancel flag and period end kept |
| `customer.subscription.deleted` | plan = Basic; credits already added stay (they were paid for) |
| `invoice.paid` | +2000 paid credits once, only for exactly $20.00 USD; anything else logs `PAID BUT NOT FULFILLED` |

An event for an account not known yet answers 500 and is not marked done: Stripe retries it. Cancel
(`POST /api/plan/cancel`) sets `cancel_at_period_end` at Stripe: Pro stays to the end of the paid month; `{"resume": true}`
undoes it. Downgrade = cancel. The usage page is `/credits` (plan, Pro status and buttons, balances, GPU usage table,
history) and `GET /api/billing/usage`.

If `RH_PRO_PRICE_CENTS` / `RH_PRO_MONTHLY_CREDITS` change, also change the Pro card text in `billing.PLANS`.

## Runbook

**Switch on (test mode first).**
1. Modal: create an account, a workspace, set a monthly spend limit, create a token (`modal token new`). On the server:
   `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`, `pip install modal` in the server's venv.
2. `RH_GPU_BACKEND=modal`, `RH_STUDY_CLASSES=cpu-mac,gpu`, `RH_PUBLIC_URL=https://stemma.pub` (the agent reaches the
   GPU endpoint through it). Optional: `RH_GPU_IMAGE` (default `pytorch/pytorch:2.4.1-cuda12.1-cudnn9-runtime`).
3. Stripe webhook endpoint: add the events `invoice.paid`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted` to the existing ones.
4. Before step 2 on a site that had the no-card test top-up: `purchase_test` credits are paid-pool credits. They do not
   make an account a paying one, but a paying account can spend them on GPUs. Take back what was not meant to
   (`rhweb balance <login>`, `rhweb grant <login> -<n> --paid`).
5. Smoke test with test keys: a test account buys $5 (card 4242...), starts a tiny GPU study, watch the log show
   `[gpu] GPU T4 started`, then `succeeded`, and `/credits` shows the GPU usage row. In Modal's dashboard the sandbox is gone.

**Watch.** Log lines `rhweb.gpu`: `gpu reaper: tearing down orphan box` (should be rare), `tearing down box ... failed`
(the reaper retries; if it repeats, check Modal's status page), `gpu job ... broke`. Query:
`SELECT status, COUNT(*), SUM(charged) FROM gpu_jobs WHERE created > strftime('%s','now','-1 day') GROUP BY status;`

**Incidents.**
- Bill running away / stuck boxes: set `RH_GPU_BACKEND=` (empty) and restart: no new jobs; then in Modal's dashboard
  stop every sandbox of app `stemma-gpu` (or `modal app stop stemma-gpu`). Running jobs end as failed and settle.
- A user says they were overcharged: `SELECT * FROM gpu_jobs WHERE user_id=?` has every job's seconds, rate and
  charge; refund with `rhweb grant <login> <n> --paid --note "..."`.
- Provider down: jobs fail at launch, nothing is charged (no box, no seconds); the study's own log shows the error.

**One process.** The reaper treats every unsettled job that this server process is not running as an orphan (that is how a
restart's jobs are ended at once), so the site must run as one process (it does: docs/ARCHITECTURE.md). Several workers
would need a per-process owner column first.

**Not built yet.** RunPod backend; per-account custom caps; a low-balance warning before a long GPU run; GPU studies
on the executor (a remote Mac) send their jobs through the site the same way, but this was tested only on the main server.
