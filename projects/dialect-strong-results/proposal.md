# Proposal

<!-- Written by /rh-novelty. Every claim about prior work must cite a key in paper/refs.bib. -->

## Direction (verbatim from user)

See `research.yaml: direction` (a reviewer read of DIALECT as it stands: theory T1–T3 exact at
tier 0; frontier + mechanism study + three arenas + controls; borderline-to-accept because the
mission-world effect is small, theory and experiments are loosely coupled, "emergence fails" is
known, and T3 has no empirical leg). Goal: continue from the controls and work towards strong
results.

## Landscape (what exists)
| Work | Year | Venue | Core idea | Limitation relevant to us | Code |
|---|---|---|---|---|---|
<!-- filled from literature/candidates.jsonl after the scouts return; the 26-row positioning
table in /home/mihir/Data/DIALECT/paper/related_work.md is the starting point -->

## Gap

Two gaps, one empirical and one in the coupling of theory to experiment.

1. **No empirical test of protocol identifiability.** T3 predicts that under a binding rate and
   task diversity the set of optimal protocols is a single orbit of per-context relabelings
   (Ĝ), which yields decoder consistency and zero-shot interoperability after alignment
   (predictions P1–P4 in `theory/t3_identifiability.md` §10). This was never tested because
   the mission world never produced informative learned protocols to align. The arena study
   changed that: co-carry self-play discovers a real protocol at every rate (I(msg; symbol)
   0.36–0.71 bits, follower TV 0.28–0.47), and ten independently seeded checkpoints per rate
   already exist. Nobody in the emergent-communication literature has a theorem-derived
   prediction of *when* independently trained protocols are relabelings of each other, with
   the rate constraint as the switch; Other-Play and QED assume or destroy symmetries rather
   than predicting when the optimum is one orbit.
2. **The failure is diagnosed but not stress-tested against the field's fixes.** The
   discovery failure on one-shot-payoff tasks is established with one learner (PPO + DIAL
   through VQ or Gumbel). Reviewers will ask whether the standard remedies — REINFORCE
   messages (RIAL), positive-signalling / positive-listening biases, autoencoder grounding,
   information-bottleneck regularisation — change the picture. They are all implementable as
   trainer flags in the same stack, so the question is answerable at n = 10 within budget.

## Sharpened contribution

**Under a binding rate, independently trained protocols on a task where self-play discovers
communication are per-context relabelings of one another: Ĝ-aligned cross-play closes the
self-play gap and a decoder fitted on one seed transfers to another, while a single global
relabeling does not — the first empirical confirmation of rate-induced protocol
identifiability (T3), obtained on the same arenas whose one-shot-payoff variants show that the
field's emergence fixes do not close the learned-vs-engineered gap.**

What is new: a theorem-derived, falsifiable prediction about the *relationship between
independently learned protocols* (not about their quality), with the rate constraint as the
switch that turns identifiability on and off, and the per-context (Ĝ) vs global (G) alignment
dichotomy that one-step referential-game theory cannot produce (Remark T3.2). Nobody has this
because (a) the theory is ours and (b) the standard emergent-communication testbeds either have
no rate constraint or no sequential public context.

## Novelty checks performed
- Closest prior work and why ours differs: <!-- filled after the reviewer agent pass -->
- Search queries run (see literature/candidates.jsonl): <!-- filled from scouts -->

## Path to a groundbreaking result

Tier 4 is: on co-carry at binding rate (vq_k2, vq_k4), Ĝ-aligned cross-play recovers ≥ 90% of
self-play success over 10 × 10 seed pairs while unaligned cross-play is at the silence level and
global-G alignment recovers materially less (P2); at slack rate (vq_k8, 3 bits > H(symbol) ≈
1.6–1.8 bits) the aligned gap reopens (the A3 switch); a lookup decoder fitted on seed A reads
seed B's codes after alignment at within-seed accuracy (P4). That is a phase diagram predicted
before the runs by a theorem, on a learned system, with the switch variable being the channel
rate. Combined with the mechanism result (which side of the channel fails is set by the reward
structure) and a negative result for the field's fixes at matched rate, the paper's spine
becomes "what learned protocols are when they exist, and why they often do not" rather than a
+0.06 on one arena.

Tier 3 is the same with 70–90% recovery or the switch only partially visible; tier 2 is
alignment working but no rate switch; tier 1 is alignment working only with G.

## Hypotheses -> experiments
| ID | Hypothesis | Experiment group | Metric | Decides if |
|---|---|---|---|---|
| H1 | Ĝ-aligned cross-play closes the self-play gap at binding rate on co-carry (P1) | xplay_cc | aligned cross-play gap (self − aligned cross, success) | gap ≤ 0.05 with 95% CI excluding the unaligned gap |
| H2 | Per-context Ĝ alignment beats global G alignment (P2) | xplay_cc | G-aligned vs Ĝ-aligned cross-play | paired difference > 0, p < 0.05 |
| H3 | The rate switch: aligned gap reopens at slack rate vq_k8 (A3) | xplay_cc | aligned gap by rate | gap(k8) > gap(k2, k4), p < 0.05 |
| H4 | Decoder consistency (P4): lookup decoder code→symbol fitted on seed A transfers to seed B after alignment | decoder_cc | cross-seed decoder accuracy | aligned ≈ within-seed; unaligned ≈ chance |
| H5 | The field's fixes (RIAL, positive-signalling/listening biases, autoencoder grounding, IB regulariser) do not close the learned-vs-engineered gap at matched rate on one-shot-payoff arenas | fixes_sl, fixes_bm, fixes_fv | val_success vs engineered, paired | every fix < 50% of the engineered gain; no fix beats silence on speaker-listener |
| H6 | T1 rate tax: learned co-carry codes carry information that is not advantage-sufficient | diag_cc | I(msg; non-symbol state) | > 0 for learned, ≈ 0 for engineered |

## Planned baselines
| Name | Year | Why it is the right comparison | Repo |
|---|---|---|---|
| DIAL (differentiable comm, current trainer) | 2016 | the champion learner; every result so far | in-repo (`macrlwlc/training/ppo.py`) |
| RIAL (REINFORCE message actions) | 2016 | the other half of Foerster et al.; removes the straight-through pathway | in-repo flag |
| Positive signalling + positive listening biases (Eccles et al.) | 2019 | the standard auxiliary losses claimed to make emergence work | in-repo flag |
| Autoencoder-grounded communication (Lin et al.) | 2021 | grounding the message in the sender's observation without a listener gradient | in-repo flag |
| IB + VQ bandwidth-efficient MARL (Farooq & Iqbal) | 2026 | most recent rate-constrained learned-comm method | in-repo flag (IB penalty on the VQ arm) |
| Global-permutation alignment (Other-Play-style symmetry class) | 2020 | the alignment a symmetric-group theory would use; the G of P2 | in-repo (`crossplay.align_global`) |

## Planned ablations
- Alignment: none / global G / per-context Ĝ (the P2 contrast).
- Rate: vq_k2 / vq_k4 / vq_k8 (binding → slack; the A3 switch).
- Context granularity for Ĝ: time buckets only / time × object region.
- Number of probe episodes for alignment (16 / 32 / 64) — alignment sample size.
- Population size sensitivity (N = 5 vs 10) for the cross-play gap CI.
- For the fixes: each auxiliary loss on / off, coefficient at two values.

## Risks and fallbacks
- Co-carry protocols may not be relabelings at all (different seeds might encode different
  things). Then H1 fails; the paper reports the measured cross-play phase diagram as a negative
  test of T3 and the mechanism story stays the spine. The result is still generated, not hand-typed.
- Ĝ context for co-carry is less rich than the mission world's (goal class is private). Public
  context = time bucket × object-position region × local wall pattern; if alignment is unstable
  with the full cell set, coarsen.
- Existing cross-play code is mission-specific (VQ only, mission context features). Port to the
  EnvSpec registry (generic dump + alignment) rather than fork.
- Compute is CPU-only; cross-play needs no training. The fixes need 4 arms × 3 arenas × 10 seeds
  ≈ 120 runs at 1.5–2.5M steps ≈ 2–3 days of wall time at ~8 concurrent processes.
