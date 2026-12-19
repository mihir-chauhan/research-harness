# Credits and the paywall

Users pay for the compute a study uses. Reading the library, the registry and the API is free.

- **Unit.** 1 credit = 1 US cent.
- **Price of a run** = model usage + compute, both measured (`billing.actual`), so a run costs in proportion to what
  it really used: a longer run costs more, a shorter one less. Runs have no time limit. Both are charged whether the
  run finishes, fails or is stopped (the tokens are spent either way); a run stopped while it waits in the queue or
  before the agent did anything is charged its seconds of compute only. Starting a run (first runs and restarts) is
  limited per account and day (`RH_DAILY_STARTS`, default 6).
  - Model usage: the tokens the author agent really used (Claude Code's own usage line, or its messages' counts when
    a run was stopped before it), priced at the list prices in `rhweb/agent/fallback.py` (`PRICES`), at 100 credits
    per dollar times `RH_MODEL_PRICE_MULT` (default 0.33, a third of list price: the owner's choice, Oct 15 2026; a 60-minute study comes to about 200 credits for its model work). The backend reports it while the run goes ("meter" lines,
    never shown); an executor sends them with its progress lines. A run whose tokens were not reported (an older
    executor) is charged its agent minutes at the measured rate instead (`AGENT_USD_PER_MINUTE`, $0.10 a minute at list price:
    finished studies used $5.4-6.0 in 60-73 minutes, Oct 2026).
  - Compute: machine time x the hourly rate of the hardware the run occupies (`COMPUTE_RATES`):
    CPU 20, T4 60, L4 100, A100 280, H100 450 credits per hour. These are cost-plus placeholders,
    to be replaced by the real provider prices plus a margin when GPU capacity is connected.
- **Plans** (`PLANS`).
  - **Basic**: every account. The free welcome credits, and credit packs to buy for more **CPU studies**.
  - **Pro**: "coming soon". It cannot be bought and no account has it. It is what will allow **GPU studies**.
  - **Buying credits does not unlock GPU studies.** A GPU study (class `gpu`: any brief whose `hardware` names a
    GPU) starts only for an account on the Pro plan (`users.plan = 'pro'`, which nothing on the site sets yet)
    **and** where a GPU host is connected (`RH_GPU_BACKEND` naming a dispatcher that exists in
    `rhweb/compute.py: GPU_BACKENDS`; none does: the main server has no GPU). Today every GPU start is refused
    (HTTP 409, "GPU studies are not open yet: they come with the Pro plan..."), whatever the balance.
- **Two kinds of credits** (the ledger's `pool` column).
  - *Free*: the welcome credits and the owner's ordinary grants.
  - *Paid*: credits that were bought, or granted as paid by the owner.
  - A CPU study spends free credits first, then paid ones. The split matters for refunds (a refund takes back
    paid credits) and for later: when Pro and a GPU host exist, a GPU study is held against paid credits alone,
    so the free allowance never rents a GPU.
- **Study classes** (`rhweb/compute.py`, capability list `RH_STUDY_CLASSES`, default `cpu-mac`). Only a CPU study
  that runs on a Mac is open. A study that needs NVIDIA's software or Linux (Isaac Sim, Isaac Lab, Isaac Gym,
  Omniverse, ManiSkill, RLBench, Habitat, ROS/Gazebo, CARLA: class `cpu-linux`) waits for a Linux worker; a GPU
  study (class `gpu`) for the list, the Pro plan and a GPU host. Neither is ever offered: the questions and the
  brief are written for the open classes (the model is told, and reads a registry without `scale: gpu|cluster`
  entries), the server takes any GPU or Linux-only option out of the questions, and a brief that still plans a
  closed class is written once more, then waits with the reason (`start_blocked.reason = class_closed`).
- **Nothing is held before the owner confirms the estimate.** After the answers the brief and its estimate are
  written; the page says "The estimated cost is N credits. We'll place a hold on your credits and return any that
  go unused." with Confirm / Cancel. The start (`/start`) and a revision (`/direction`) carry `confirm_credits`;
  without it, or with a number that is not the estimate as it stands, the answer is 409 and nothing is held
  (`billing.confirm`).
- **The gate is at run start** (`Pipeline._hold`, used by a first run, a restart and a revision), before the run
  joins the queue: a closed class -> 409 (a GPU study: "GPU studies are not open yet..."); not enough credits -> 402 with the numbers; in
  both cases nothing is held, nothing is queued and the day's start count is given back. The study page shows the
  same sentence before the button is pressed (`start_blocked` in `GET /api/projects/{id}`).
  A study that joined the line with its answers before Oct 15 2026 (the retired `RH_AUTO_START`) passes the same
  gate when its turn comes and its brief is written (`Runner._admit`). A study refused there ends as failed with the
  same sentence, with nothing held and nothing charged.
- **The estimate** is the agent's usual token use for the brief's `est_minutes` (`AGENT_USD_PER_MINUTE`) plus the
  machine time for as long (`billing.estimate`). It is what is held, not a price.
- **Hold, then settle.** Confirming the estimate puts it on hold. While the run goes, the platform checks every
  `HOLD_CHECK_S` (20 s) what it has used; when that comes within half a step of the hold it holds another step
  (half the estimate, at least 50 credits) from the balance (`Ledger.top_up`, with a line in the study's log).
  When the balance cannot cover what the run has already used, the run is stopped with "Your credits ran out..."
  (status failed): its work is kept, and run again after adding credits it continues from where it stopped. When the
  run ends (finished, failed, stopped) the hold is released and the measured usage is charged in full
  (`Ledger.settle`): what was not used comes back, and past the hold the rest comes from the balance, never taking
  it below zero. A run that cannot start for lack of credits returns HTTP 402 and holds nothing.
- **Welcome credits.** An account that can start studies gets `RH_SIGNUP_CREDITS` (default 500 = $5) once: at
  sign-in, or with its first study if it was invited after it last signed in. An account that cannot run anything
  gets none. They are once per *person* as well: `welcome_claims` keeps a keyed hash of whom they went to (an email
  account's mailbox, with the `+tag` taken off and, at Gmail, the dots and googlemail.com; a Google account's id;
  otherwise the login), so an alias of the same address (`ada+1@`, `a.d.a@gmail.com`) or an account deleted and
  made again gets none. Accounts welcomed before the claims existed are claimed at every start
  (`account.claim_past_welcomes`). Separate GitHub, Google and email identities of one person are still separate.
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
    rhweb grant <login> 2000 --paid --note "..."  # paid credits (e.g. someone paid another way)
    rhweb grant <login> -500                      # take credits back
    rhweb balance <login>                         # both balances and the last ledger rows

A grant for a login that has not signed in yet creates the account and waits there; the welcome credits still
come at the first sign-in, on top of it.

One exception: an account that already has free credits written into the ledger by hand under the note "manual
grant by Mihir" (not through `RH_PENDING_GRANTS`) gets no welcome credits on top when it is let in later: those
were its credits. Give more with `rhweb grant` if that is wanted.

On a host where there is no shell on the database (the site on Render), the same grant goes into the server's
settings: `RH_PENDING_GRANTS="some-login=500"` (comma separated; `=2000!paid` for paid credits). Each pair is
applied once, ever, when the server starts, as a ledger row with the note "manual grant by Mihir" and a unique
reference, so a restart does not repeat it. A pair is also skipped when the account already has a grant of that
amount whose note begins "manual grant by Mihir": a grant written by hand under that note is the same grant, not a
second one. The setting can stay or be removed afterwards.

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

All of these cost nothing while no run is going. What opening GPU studies takes (the Pro plan first: its price,
how it is bought, and a way to put an account on it; none of that exists), and then for the host:
1. A dispatcher in `rhweb/compute.py: GPU_BACKENDS` that starts a container on the provider for one run, runs
   the study's experiments there, streams the log, fetches the results and always stops the machine (also on
   Stop, a failure and server restart). The agent itself stays on the main server.
2. A hard ceiling on spend at the provider (prepaid balance or spend limit), so a bug cannot run up a bill.
3. `COMPUTE_RATES` set from the provider's real price plus a margin, and `RH_GPU_BACKEND=<name>`.
4. Before switching it on, look at accounts holding `purchase_test` credits (`rhweb balance <login>`): credits
   from the no-card test top-up count as paid and would rent GPU time. Take back what was not meant to.
5. The dispatcher must run a study as the class its hold was taken for (GPU hold rows are all in the paid
   pool), not as the brief reads later.
6. The provider account and its payment method are the owner's decision: nothing here signs up or pays.

## Buying credits by card (Stripe Checkout)

Built, and **off until the keys are in the server's environment**. With test keys it runs in Stripe's test
mode; real money needs live keys and one more switch. Test or live is decided by environment values only:
there is no key in the code or the repository.

How it works (`billing.StripeCheckout`, routes in `rhweb/app.py`):
1. "Buy" on `/credits` posts to `/api/credits/checkout`. The server asks Stripe for a Checkout Session for
   that pack (price and name sent inline from `PACKS`: **no products or prices to create in the dashboard**),
   notes it in the `payments` table, and sends the browser to Stripe's page. The card is typed there. No
   card data reaches this server and no Stripe script runs on the site (the publishable key is not needed).
2. **Success and cancel pages.** Stripe sends the browser back to `/credits?paid=1&payment=<id>` or
   `/credits?paid=0`. Coming back adds nothing: the page reads the payment's row and says "Payment received",
   "on its way" or "did not go through".
3. **The webhook.** Stripe calls `POST /stripe/webhook`. The server checks the `Stripe-Signature` header with
   the webhook secret (HMAC-SHA256 over the raw body, at most 5 minutes old) and refuses anything else (400).
4. **No double credit.** Every event id is acted on once (`stripe_events`), and every thing an event reports
   is one ledger row with a unique `ref` (`stripe:<session>` for the purchase, `stripe:adj:<payment>:...` for
   what refunds and disputes take back or return): a
   repeat, a retry or two deliveries at the same moment change nothing more.

| Event | What the site does |
|---|---|
| `checkout.session.completed`, `checkout.session.async_payment_succeeded` | Paid: the pack's credits go to the paid pool, if the session is a one-off payment for one of our packs, the amount before tax and the currency are the pack's price in USD, the mode (test or live) is the key's, and the account exists. Completed but not yet paid (a slow payment method): nothing until the money arrives |
| `checkout.session.async_payment_failed`, `checkout.session.expired` | No credits were given, none are taken. The payment's row says `failed` or `expired` |
| `charge.succeeded` | Keeps the address of Stripe's receipt page; the credits page links it |
| `charge.refunded` | Takes back the same share of the pack's credits as the share of money refunded (all of them for a full refund), once. Credits already spent are taken back too: the balance goes below zero and nothing can start until it is topped up |
| `charge.dispute.created` | Withdraws that payment's remaining credits while the dispute (or the bank's inquiry) is open |
| `charge.dispute.closed` | Lost: the credits stay withdrawn. Any other ending: they are returned, less what refunds have sent back to the card |

A payment that was taken but cannot be matched (the pack's price changed while the page was open, another
currency, an account that is gone) gets **no** credits by guesswork: the server log gets a line
`stripe: PAID BUT NOT FULFILLED session=... `, the row says `unfulfilled`, and the owner settles it by hand
(`rhweb grant <login> <n> --paid`, or a refund in the dashboard). Search the log for it after any price change.

What has been taken back for a payment is read from the ledger inside one transaction, so the order events
arrive in does not matter (a refund after a dispute, a dispute after a part refund, a refund reported before the
payment itself): the account never loses more than the pack gave and never keeps credits whose money went back.

### Paying inside the page: the "Add credits" window, saved cards

The credits page is the balance and one **Add credits** button. It opens a window (`static/credits.js`) with the
balance, amounts of $5, $10, $25, $50 or **Other** (whole cents, $5 to $1,000: `CREDITS_MIN_CENTS`, `CREDITS_MAX_CENTS`,
checked again on the server), a summary (credits, estimated tax, total due), the account's saved cards and Stripe's own
card form (the Payment Element, in Stripe's frames on js.stripe.com: no card number reaches this site), and one
**Buy $X of credits** button. One credit is one cent; there are no bonus packs in this window.

- **How it pays.** `POST /api/credits/pay` makes a PaymentIntent on the account's Stripe customer (`stripe_customers`,
  one per account and mode) with `setup_future_usage=off_session`, so the card is kept for next time. A saved card
  (`payment_method`, checked to belong to that customer) is confirmed by the server in the same request; a new card is
  confirmed by the page with `stripe.confirmPayment` (a bank that wants 3-D Secure shows its check over the page). Bank
  debits, Cash App, Klarna, Amazon Pay, Affirm and Afterpay are kept out of the form (`EXCLUDED_METHODS`): their money
  takes days or they pay on a page of their own.
- **How credits arrive.** Never from the page's word. Stripe's `payment_intent.succeeded` or `charge.succeeded` webhook,
  or the server asking Stripe while the page waits (`GET /api/credits/payments/<id>`, at most every 2 s): whichever is
  first writes the purchase under `stripe:pi:<intent>`, the others find it there. Only Stripe's exact amount for the
  payment we opened, in USD, is credited; anything else is `unfulfilled` and logged as PAID BUT NOT FULFILLED.
  Refunds and disputes work as for packs.
- **Keys.** The window needs `RH_STRIPE_PUBLISHABLE_KEY` (`pk_test_...` or `pk_live_...`, the same mode as the secret
  key) besides the two keys above; without it there is no Add credits button. The webhook endpoint should also send
  `payment_intent.succeeded` (it works without, through `charge.succeeded` and the server's own question).
- **Tax.** `RH_STRIPE_TAX` applies to hosted Checkout only. The window shows estimated tax $0.00 and collects none.
- The hosted Checkout route for packs (`POST /api/credits/checkout`) is still there, unused by the pages.

### Paying for one study (the study's own page)

A study that cannot start for lack of credits says so where the person is: its cost, the balance, and two buttons.
"Add credits" opens the same window as on `/credits`. "Pay $X for this study" (`POST /api/credits/pay` with `project`, shown only when
card payments are on) opens the same window for that study's cost: one credit per cent, the brief's estimate, or the
smallest study's estimate when the study is still at its questions. It is the same payment as a pack's in every other
way: the credits (paid pool) come on Stripe's word, once, under `stripe:pi:<intent>`; a refund or dispute takes them back;
the `payments` row says `study` where a pack has its name and keeps the study's id.

- **Stripe's minimum.** Stripe takes no card payment under 50 cents. A study that costs less is paid for with 50 cents,
  and the credits it does not use stay in the balance; the button and the note beside it say so (`billing.study_payment`).
- **Coming back.** Stripe returns the browser to `/p/<id>?paid=1&payment=<ours>` (or `?paid=0`). The page asks
  `GET /api/credits/payments/<ours>` until the webhook has been heard, then carries on by itself in the browser that
  left to pay: the answers that were typed are sent (they are kept in the tab while it is away), or the run is started.
  Any other browser, or a payment confirmed late, finds the credits in the balance and the start button enabled.
- No payment page opens for a GPU study (it needs Pro, not credits), for a run in progress, or for an account that
  already has the credits (409, nothing charged).

Only accounts that may start studies can buy (`RH_DAILY_CARD_CHECKOUTS`, 20 payment pages a day per account). With Stripe on, the no-card test top-up is closed for everyone.

| Setting | What | Default |
|---|---|---|
| `RH_STRIPE_SECRET_KEY` | Stripe secret key (`sk_test_...` or `sk_live_...`) | empty: card payments off |
| `RH_STRIPE_WEBHOOK_SECRET` | signing secret of the webhook endpoint (`whsec_...`); test and live each have their own | empty: card payments off |
| `RH_STRIPE_LIVE` | `1` lets a live key work. Without it a live key is ignored (a line in the log says so) | `0` |
| `RH_STRIPE_TAX` | `1` asks Stripe Tax to add sales tax at checkout (set Stripe Tax up in the dashboard first) | `0` |

Keys live in the server's environment file only: never in the repository, never in a log. The agent's
environment is an allow-list and drops every name with SECRET in it, so a study never sees them.

### Set-up, test mode (the owner, about 10 minutes)

1. Stripe dashboard, **Test mode** on. Developers > API keys: copy the **Secret key** (`sk_test_...`).
2. Developers > Webhooks > Add endpoint (an "event destination"):
   - URL: `https://stemma.pub/stripe/webhook`
   - Events (8): `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
     `checkout.session.async_payment_failed`, `checkout.session.expired`, `charge.succeeded`,
     `charge.refunded`, `charge.dispute.created`, `charge.dispute.closed`
   - Save, then reveal the **Signing secret** (`whsec_...`).
3. On the server, add to the environment file and restart:
   `RH_STRIPE_SECRET_KEY=sk_test_...` and `RH_STRIPE_WEBHOOK_SECRET=whsec_...`
4. Try it: `/credits` shows "Stripe is in test mode". Buy the Starter pack with card `4242 4242 4242 4242`,
   any future date, any CVC. You land on "Payment received. 1000 credits..." with a Receipt link, and
   `rhweb balance <login>` shows a `purchase` row. In Stripe, the webhook's page shows 200s.
5. Resend that event from the webhook's page: the answer says `duplicate` and the balance does not move.
6. Refund the payment in the dashboard (Payments > the payment > Refund): the 1000 credits are taken back.
   Card `4000 0000 0000 0259` makes a payment that is disputed: the credits are withdrawn.
   Card `4000 0000 0000 0002` is declined on Stripe's page: nothing reaches the site.

### Go-live checklist (the owner; real money)

1. **Business details.** Activate the Stripe account: legal name or business, address, tax ID or SSN, bank
   account for payouts. Settings > Business > Public details: the name, support email and site people see;
   the **statement descriptor** (what appears on a card statement, e.g. `STEMMA.PUB`).
2. **Receipts.** Settings > Emails (Customer emails): switch on "Successful payments" and "Refunds". Stripe
   then emails a receipt to the address typed at checkout. The credits page links the same receipt.
3. **Tax.** Decide with an accountant whether sales tax or VAT applies to compute credits where your buyers
   are. If it does: set up Stripe Tax (Settings > Tax: origin address, product tax category, registrations),
   then set `RH_STRIPE_TAX=1`. If not, leave it off.
4. **Products and prices.** None to create in Stripe. Confirm the packs in `rhweb/billing.py: PACKS`
   (Starter $10 = 1000, Lab $50 = 5500, Group $200 = 24000). Change them only when no checkout page is open,
   or expect a "PAID BUT NOT FULFILLED" line to settle by hand.
5. **Refund policy and terms.** Write them, link them on the site and in Stripe's Checkout settings
   (Settings > Checkout and Payment Links > Policies).
6. **Payment methods.** Settings > Payment methods: cards on. Slow methods (bank debits) work, with credits
   arriving when the money does; switch them off if you want cards only. Leave Adaptive Pricing as it is:
   the site asks for USD on every checkout.
7. **Live keys.** Dashboard with Test mode **off**: Developers > API keys, copy `sk_live_...`.
8. **Live webhook.** Add the endpoint again in live mode: `https://stemma.pub/stripe/webhook`, the same 8
   events. Copy its own `whsec_...`.
9. **Test credits.** Credits bought with test cards are ordinary paid credits and stay after the switch. Take them
   back first: `rhweb balance <login>`, then `rhweb grant <login> -<n> --paid --note "test purchase"`.
10. **Server.** `RH_STRIPE_SECRET_KEY=sk_live_...`, `RH_STRIPE_WEBHOOK_SECRET=<live whsec>`,
   `RH_STRIPE_LIVE=1`, restart. `/credits` no longer says test mode.
11. **One real purchase.** Buy the smallest pack with a real card, check the credits and the receipt email,
    then refund it in the dashboard and check the credits are taken back.
12. **Watch.** Stripe's webhook page should show only 200s (a 429 during a burst is retried by Stripe). Turn
    on Radar's default rules and dispute emails. Back up `platform.db`: the ledger is the record of who paid.

### Not built

- A refund that later fails at Stripe (rare; `charge.refund.updated`) leaves its credits taken back: give them
  again by hand with `rhweb grant <login> <n> --paid`.
- A refund or dispute for a payment the site does not know (yet) is kept (`stripe_parked`) and acted on when that
  payment's own event arrives; the log says so. One that never matches a payment stays there, harmless.

- Invoices with a buyer's company details (Stripe can make them; it charges for it).
- A page for the owner listing payments: use the Stripe dashboard and `rhweb balance <login>`.
- Per-account spending limits and a low-balance warning before long GPU runs.

## A deleted account (`rhweb/account.py`)

A person deletes their own account at `/account/delete` (linked from the foot of `/credits`): the account name
typed again, and for each public paper a choice, keep it public (it stays as it is, byline included, with no
owner and no study) or delete it. `POST /api/account/delete` acts for the signed-in account only. Runs still
going are stopped first (409 `busy` until they have; the page asks again), then:

- Stripe: payment pages still open are expired, and a Stripe customer kept for the account (saved cards) is
  deleted. GitHub: the site's authorization is removed (`DELETE /applications/{client_id}/grant`). Each is best
  effort; a service that does not answer does not keep the account.
- One transaction removes the account's rows: studies, chat, activity, the papers chosen for deletion and their
  reviews, the ledger (credits are lost, purchased ones too), sessions, daily counters, activity days, the
  invitation and its request. Card payments that got past `open` are copied to `payments_kept` first, with
  no user id: the books keep the amount, the pack and Stripe's ids.
- `deleted_accounts` keeps an HMAC of the login (keyed with the token key), not the login: an account made again
  under that name gets no welcome credits, and `RH_PENDING_GRANTS` does not make it again. Its `welcome_claims`
  row (an HMAC of the mailbox, Google id or login) stays too: signing up again under a new login gets no second welcome.
- Then the files: workspaces, transcripts, push copies, local mirrors, executor copies, deleted papers' folders.

A payment completed after the deletion (an old Checkout tab) finds no account: no credits, and the log line
`PAID BUT NOT FULFILLED` asks the owner to refund it.

Order, and what a failure leaves: open payment pages are closed first; the rows go in one transaction (a run that
started meanwhile stops it with a 409 and nothing is changed); only then are the saved cards and the GitHub access
taken away, and the files removed. A crash after the commit can leave files that nothing points at (the log says
`file(s) could not be removed`); remove them by hand. An invitation request a signed-in person filed for another
address carries their login and goes with their account.
