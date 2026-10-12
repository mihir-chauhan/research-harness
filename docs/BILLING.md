# Credits and the paywall (design; payments are stubbed)

Users pay for the compute a study uses. Reading the library, the registry and the API is free.

- **Unit.** 1 credit = 1 US cent.
- **Price of a run** = agent fee + compute. The agent fee is owed once the author agent has been at work for more
  than a minute (`FEE_GRACE_S`), whether the run then finishes, fails or is stopped: the model usage it stands for
  is spent either way. A run stopped while it waits in the queue, during repository set-up or in the agent's first
  minute is charged its compute only. Starting a run (first runs and restarts) is limited per account and day
  (`RH_DAILY_STARTS`, default 6).
  - Agent fee: the model usage that plans, codes, analyses and writes. Flat per study size:
    quick 150 credits, full 2500 credits (`AGENT_FEE`).
  - Compute: machine time x the hourly rate of the hardware the run occupies (`COMPUTE_RATES`):
    CPU 20, T4 60, L4 100, A100 280, H100 450 credits per hour. These are cost-plus placeholders,
    to be replaced by the real provider prices plus a margin when GPU capacity is connected.
- **Two kinds of credits** (the ledger's `pool` column).
  - *Free*: the welcome credits and the owner's ordinary grants. They pay for **CPU studies only** (class `cpu-basic`).
  - *Paid*: credits that were bought, or granted as paid by the owner. They pay for anything.
  - A CPU study spends free credits first, then paid ones. A **GPU study** (class `gpu`: any brief whose
    `hardware` names a GPU) is held against paid credits alone, so no amount of free credits rents a GPU.
- **GPU studies are closed until a GPU host is connected.** The main server has no GPU. A GPU study starts
  only when `RH_GPU_BACKEND` names a dispatcher that exists in `rhweb/compute.py: GPU_BACKENDS`; none does yet,
  so today every GPU start is refused (HTTP 409, "GPU studies are not open yet"), whatever the balance.
- **The gate is at run start** (`Pipeline._hold`, used by a first run, a restart and a revision), before the run
  joins the queue: no GPU host -> 409; not enough credits of the right kind -> 402 with the numbers; in both cases
  nothing is held, nothing is queued and the day's start count is given back. The study page shows the same
  sentence before the button is pressed (`start_blocked` in `GET /api/projects/{id}`).
- **Hold, then settle.** Approving a brief puts the estimate on hold. When the run ends (finished,
  failed, stopped) the hold is released and the actual usage is charged, never more than the hold.
  A run that cannot start for lack of credits returns HTTP 402 and holds nothing.
- **Welcome credits.** An account that can start studies gets `RH_SIGNUP_CREDITS` (default 500 = $5) once: at
  sign-in, or with its first study if it was invited after it last signed in. An account that cannot run anything
  gets none.
- **Packs.** Starter $10 = 1000, Lab $50 = 5500, Group $200 = 24000 credits (`PACKS`).

## What exists in code

`rhweb/billing.py`: `estimate()`, `actual()`, `study_class()`, `Ledger` (append-only `ledger` table: `grant`,
`grant_paid`, `purchase`, `purchase_test`, `hold`, `release`, `charge`, each row in the `free` or `paid` pool;
`balances()` gives both), and `TestCheckout`, which adds a pack's credits to the paid pool without charging
anything and labels the row `purchase_test`. The credits page shows a "Test mode" notice and both balances.
`StripeCheckout` is a marked TODO that does nothing. `rhweb/compute.py` holds the (empty) list of GPU hosts.

Rows written before the pools existed have no pool and are read by their kind (purchases paid, the rest free);
no data is rewritten on upgrade.

## The owner's grant

    rhweb grant <login> 500                       # free credits: CPU studies
    rhweb grant <login> 2000 --paid --note "..."  # paid credits: also GPU studies (e.g. paid another way, or a gift)
    rhweb grant <login> -500                      # take credits back
    rhweb balance <login>                         # both balances and the last ledger rows

## A GPU host (not connected; prices read 2026-10-12)

The OVH SYS-4 server is CPU only, so GPU studies need a second, rented machine that exists only while a run
uses it. USD per GPU-hour, on demand, billed by the second unless noted, as the providers' pricing pages
showed them on 2026-10-12 (read through a page summariser: check again before committing to one):

| Provider | 24 GB entry | A100 80 GB | H100 80 GB | Notes |
|---|---|---|---|---|
| RunPod pods, community | RTX 3090 0.22, RTX 4090 0.34, L4 0.44 | 1.19 | 1.99 | cheapest; peer-hosted machines; prepaid balance |
| RunPod pods, secure | L4 0.49, RTX 4090 0.74 | 1.59 | 2.89 | data-centre hosts; prepaid balance |
| Modal | T4 0.59, L4 0.80 | 2.50 | 3.95 | plus CPU and memory (about 0.1 to 0.2 more); a documented sandbox for untrusted code; 30 USD of free credit a month |
| Hyperstack | A4000 0.15, A6000 48 GB 0.50 | 1.35 to 1.60 | 2.50 to 3.20 | by the minute; API not checked |
| Lambda | none under A10 1.29 | 1.99 (another Lambda page says 2.79) | 3.99 to 4.29 | by the minute |
| Vast.ai | about 0.29 for an RTX 4090 (third-party figure, not verified) | not found | about 1.47 (third-party, not verified) | strangers' machines: the host can read what runs; not for users' studies |

All of these cost nothing while no run is going. What connecting one takes:
1. A dispatcher in `rhweb/compute.py: GPU_BACKENDS` that starts a container on the provider for one run, runs
   the study's experiments there, streams the log, fetches the results and always stops the machine (also on
   Stop, timeout and server restart). The agent itself stays on the main server.
2. A hard ceiling on spend at the provider (prepaid balance or spend limit), so a bug cannot run up a bill.
3. `COMPUTE_RATES` set from the provider's real price plus a margin, and `RH_GPU_BACKEND=<name>`.
4. The provider account and its payment method are the owner's decision: nothing here signs up or pays.

## Going live (not done)

1. Create a payment-processor account (needs the owner's decision and bank details).
2. Fill in `StripeCheckout` (the `Checkout` contract, `buy()`): create a hosted checkout session
   for the pack, and credit the ledger (kind `purchase`, paid pool) only from the processor's signed webhook.
3. Add refunds as negative `purchase` rows; keep the ledger append-only.
4. Add per-account spending limits and a low-balance warning before long GPU runs.
