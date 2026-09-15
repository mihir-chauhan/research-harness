# Experimental protocol (frozen 2026-09-15, before the results phase)

## Tasks
| task | arena / config | horizon | train steps | reference arms |
|---|---|---|---|---|
| cocarry | `cocarry` (EnvSpec registry) | 48 | 1.5M | engineered, oracle, silence |
| speaker_listener | `speaker_listener`, sparse | — | 2.0M | engineered, oracle, silence |
| speaker_listener_dense | `speaker_listener`, `shaping=0.1` | — | 2.0M | engineered, oracle, silence |
| bimanual | `bimanual`, `entropy_coef=0.05` | — | 1.5M | engineered, oracle, silence |
| mission_fv_h48d8 | mission world, 16×16, 8 distractors, class-blind UGV, horizon 48 | 48 | 2.5M | nl_scripted (structured-record engineered sender), oracle, silence |
Switch arms (co-carry only): `vq_k32` (slack rate), `fixed_goal=true` (no task diversity; tag `ccfix`).

## Learner and channels
DIAL-style PPO (`macrlwlc.training.ppo`, config `configs.default()`), shared trunk off; message
through a VQ channel (`vq_k4`: 1 symbol, K = 4 → 2 bits/decision; `vq_k2`, `vq_k8`, `vq_k32`),
CategoricalChannel (`cat_k4`) or DRU/ST-DRU (2 bits). Bits per decision = log2 K (or n_bits),
counted on both agents' messages; the engineered arm's bits are measured empirically.

## Seeds and evaluation
- Seeds 0–9 for every reported arm (n = 10). Seed-paired statistics throughout.
- Training evaluation and all *selection* use the frozen VAL suite (`eval_suites.VAL_KEYS`, 64
  episodes, greedy policies). The frozen TEST suite (`TEST_KEYS`, 64) is reserved for the
  confirmatory tables of the results phase (`scripts/eval_test.py` re-evaluates saved checkpoints);
  it is never used for selection.
- Cross-play: alignment fitted on 128 probe episodes from a PRNG family disjoint from VAL/TEST
  (base 1_000_000); mixed teams evaluated on the 64 VAL keys; seed-level cluster bootstrap (2000)
  for every CI; ordered seed pairs (90) as the off-diagonal.

## Metrics
`val_success` (task success on VAL), `bits_per_decision`; cross-play: `crossplay_gap_aligned`
(self − Ĝ-aligned cross-play, primary, lower is better), `crossplay_gap_unaligned`,
`recovery_fraction` = (aligned − identity)/(self − identity), `decoder_transfer_acc`.

## Hypothesis tests (pre-registered in proposal.md; confirmatory versions on TEST where applicable)
- H1: TOST equivalence of Ĝ-aligned cross-play and self-play at vq_k4, margin 0.05 (primary).
- H2: Ĝ − G > 0 (cluster bootstrap); now *also* judged against the probe-selected best single
  relabelling (`oracle_global`) and the shuffled-cell null — added in setup before any n = 10 study
  was read for H2, recorded in results/notes/2026-09-14_setup_finding.md.
- H3a/H3b: recovery under vq_k32 and fixed goal.
- H4: cross-seed decoder accuracy aligned > unaligned, both vs within-seed and majority chance.
- H5: each fix vs DIAL vq_k4 at matched rate, seed-paired t-test, Holm within each arena's family
  of six fixes; H5b (a fix reaching the oracle) is the headline-changing outcome.
- α = 0.05 throughout; Holm within pre-declared families only.

## Tuning budgets
- Ours (DIAL/PPO): default trainer config, no per-arena tuning except the documented bimanual
  entropy coefficient (0.05) applied to *every* arm on that arena.
- Fixes with a coefficient (Eccles, AE, IB): 3 values × seeds 0–2 on speaker_listener VAL; the
  best mean is promoted unchanged to every task. DRU/ST-DRU/RIAL: no tuning. The champion had
  no coefficient sweep at all, so no baseline is under-tuned relative to it.

## Hardware
CPU only (JAX_PLATFORMS=cpu), 48-core host shared with other jobs, ≤ 8 parallel training
processes; per-run wall time 4–13 min (mission 11–13 min). No GPU was used for any number.
