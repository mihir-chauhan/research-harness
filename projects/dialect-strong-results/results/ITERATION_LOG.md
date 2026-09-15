# Iteration log

## 001 — message dropout 0.25 (mechanism) — no_change
Diagnosis: the aligner is at the relabelling ceiling; the residual is receiver brittleness (silence
cross-play 0.125 vs 0.62 for silence-trained receivers) plus 26 % sender disagreement. Change: zero the
transmitted message with p = 0.25 during training. Result (n = 10, co-carry): Ĝ-aligned gap 0.265 → 0.209
(paired p = 0.19), recovery 0.60 → 0.70 (p = 0.04), self-play unchanged (0.81), silence control only
0.125 → 0.176, Ĝ now 0.06 above the best single relabelling. Pre-registered prediction (gap ≤ 0.20,
p < 0.05; silence ≥ 0.40) not met → discarded. What we learned: receivers keep off-loading state
estimation onto the channel even when the message is absent a quarter of the time; the brittleness is
to *foreign code semantics*, not to missing messages. Next: dose-response at 0.5 (cheap), then
population exposure (train against other seeds' senders).

## 002 — message dropout 0.5 (tune, dose-response) — worse
Ĝ-aligned gap 0.265 → 0.183 (paired p = 0.12) but self-play 0.811 → 0.677 (p = 0.035) and absolute
Ĝ cross-play 0.546 → 0.493; silence control 0.125 → 0.226. Lesson: absence training does not buy
robustness to foreign codes; it buys less use of the channel. Dropout is closed as a direction.

## 003 — other-play over the codebook label symmetry, p = 0.5 (mechanism) — no_change (trade-off)
Receivers become label-invariant exactly as designed: identity cross-play 0.15 → 0.36, silence
0.13 → 0.36, random relabelling = Ĝ = 0.54. But self-play falls 0.81 → 0.65 (p = 0.004) and the
absolute Ĝ cross-play does not move (0.55 → 0.54): the Ĝ-aligned gap shrinks (0.27 → 0.11, p = 2e-4)
only because self-play fell. Lesson: a receiver that cannot use the labelling can only read
permutation-invariant features of the message stream, so invariance to the Ĝ-orbit costs channel
capacity; identifiability becomes trivial and useless. Three non-improving iterations (mechanism,
tune, mechanism) → move type changes to theory.
