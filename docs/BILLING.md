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
- **Hold, then settle.** Approving a brief puts the estimate on hold. When the run ends (finished,
  failed, stopped) the hold is released and the actual usage is charged, never more than the hold.
  A run that cannot start for lack of credits returns HTTP 402 and holds nothing.
- **Welcome credits.** An account that can start studies gets `RH_SIGNUP_CREDITS` (default 500 = $5) once: at
  sign-in, or with its first study if it was invited after it last signed in. An account that cannot run anything
  gets none.
- **Packs.** Starter $10 = 1000, Lab $50 = 5500, Group $200 = 24000 credits (`PACKS`).

## What exists in code

`rhweb/billing.py`: `estimate()`, `actual()`, `Ledger` (append-only `ledger` table: `grant`,
`purchase_test`, `hold`, `release`, `charge`), and `TestCheckout`, which adds a pack's credits
without charging anything and labels the row `purchase_test`. The credits page shows a "Test mode"
notice.

## Going live (not done)

1. Create a payment-processor account (needs the owner's decision and bank details).
2. Implement a `Checkout` class with the same `buy()` contract: create a hosted checkout session
   for the pack, and credit the ledger only from the processor's signed webhook.
3. Add refunds as negative `purchase` rows; keep the ledger append-only.
4. Add per-account spending limits and a low-balance warning before long GPU runs.
