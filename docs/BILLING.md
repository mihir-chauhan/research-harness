# Credits and the paywall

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
`StripeCheckout` sells the packs by card when the Stripe keys are set (below). `rhweb/compute.py` holds the (empty) list of GPU hosts.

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
4. Before switching it on, look at accounts holding `purchase_test` credits (`rhweb balance <login>`): credits
   from the no-card test top-up count as paid and would rent GPU time. Take back what was not meant to.
5. The dispatcher must run a study as the class its hold was taken for (GPU hold rows are all in the paid
   pool), not as the brief reads later.
6. The provider account and its payment method are the owner's decision: nothing here signs up or pays.

## Buying credits by card (Stripe Checkout)

Built, and **off until the keys are in the server's environment**. With keys it runs in Stripe's test mode;
real money needs one more switch.

How it works (`billing.StripeCheckout`, routes in `rhweb/app.py`):
1. "Buy" on `/credits` posts to `/api/credits/checkout`. The server asks Stripe for a Checkout Session for
   that pack (price and name sent inline from `PACKS`: **no products or prices to create in the dashboard**)
   and sends the browser to Stripe's page. The card is typed there. No card data reaches this server, and no
   Stripe script runs on the site (the publishable key is not needed).
2. Coming back to `/credits?paid=1` gives nothing: it only says the credits are on their way.
3. Stripe calls `POST /stripe/webhook`. The server checks the `Stripe-Signature` header with the webhook
   secret (HMAC-SHA256, at most 5 minutes old), then adds the pack's credits to the paid pool only if the
   event is a paid `checkout.session.completed` (or `async_payment_succeeded`) for one of our packs, the
   amount and currency Stripe reports are the pack's price, the mode (test or live) matches the key, and
   the account exists. The ledger row carries `ref = stripe:<session id>`, which is unique: the same
   payment reported twice adds credits once.
4. Only accounts that may start studies can buy. With Stripe on, the no-card test top-up is closed for everyone.

| Setting | What | Default |
|---|---|---|
| `RH_STRIPE_SECRET_KEY` | Stripe secret key (`sk_test_...`, later `sk_live_...`) | empty: card payments off |
| `RH_STRIPE_WEBHOOK_SECRET` | signing secret of the webhook endpoint (`whsec_...`) | empty: card payments off |
| `RH_STRIPE_LIVE` | `1` lets a live key work. Without it a live key is ignored (a line in the log says so) | `0` |

Keys live in the server's environment file only: never in the repository, never in a log. The agent's
environment is an allow-list and drops every name with SECRET in it, so a study never sees them.

### Set-up, test mode (the owner, about 10 minutes)

1. Stripe dashboard, **Test mode** on. Developers > API keys: copy the **Secret key** (`sk_test_...`).
2. Developers > Webhooks > Add endpoint (an "event destination"):
   - URL: `https://stemma.pub/stripe/webhook`
   - Events: `checkout.session.completed` and `checkout.session.async_payment_succeeded`
   - Save, then reveal the **Signing secret** (`whsec_...`).
3. On the server, add to the environment file and restart:
   `RH_STRIPE_SECRET_KEY=sk_test_...` and `RH_STRIPE_WEBHOOK_SECRET=whsec_...`
4. Try it: `/credits` shows "Stripe is in test mode". Buy the Starter pack with card `4242 4242 4242 4242`,
   any future date, any CVC. Within seconds the balance shows 1000 more purchased credits, and
   `rhweb balance <login>` shows a `purchase` row. In Stripe, the webhook's page shows a 200.
5. Send the same event again from the webhook's page ("Resend"): the answer is `{"credits": 0}` and the
   balance does not move.

### Going live (the owner; real money)

1. Activate the Stripe account (business details, bank account). Settings > Business: the public name and
   the statement descriptor people will see on their card statement.
2. Decide the pack prices (`PACKS` in `rhweb/billing.py`) and the refund policy, and say so on the site.
3. Dashboard with Test mode **off**: copy the live secret key (`sk_live_...`); add the webhook endpoint
   again in live mode (same URL, same two events; live has its own `whsec_...`).
4. On the server: `RH_STRIPE_SECRET_KEY=sk_live_...`, `RH_STRIPE_WEBHOOK_SECRET=<live whsec>`,
   `RH_STRIPE_LIVE=1`, restart. `/credits` no longer says test mode.
5. Buy the smallest pack with a real card once and check the ledger row, then refund it in the dashboard.

### Not built yet

- Refunds and disputes do not take credits back by themselves: refund in the dashboard, then
  `rhweb grant <login> -<credits> --paid --note "refund <session id>"`. (Next: handle `charge.refunded`.)
- Receipts are Stripe's own emails (switch them on in Settings > Emails). No invoices, no tax handling
  (Stripe Tax is a setting and a decision).
- Per-account spending limits and a low-balance warning before long GPU runs.
