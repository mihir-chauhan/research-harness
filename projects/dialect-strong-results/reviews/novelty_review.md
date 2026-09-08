# Novelty review (adversarial reviewer agent, 2026-09-08) and responses

## Concerns (ranked by the reviewer) and what changed

1. **Rate switch (H3) mis-specified and confounded with alphabet size.** T3/P1 defines A3-binding as the frontier at the operating rate being strictly below the free-communication envelope. On co-carry `vq_k8` (0.892) is below the oracle (0.980, p < 0.001), so A3 still binds at 3 bits; and `vq_k2` self-play is n.s. vs silence, so there is no gap to close there. A reopened gap at K = 8 could be a finite-probe artefact (8! permutations per context, unused codewords; P7).
   **Response (adopted).** "Binding" is now defined operationally before any run: rate R binds iff self-play at R is below the oracle envelope with p < 0.05 (paired). The primary identifiability test is `vq_k4` (binding, well above silence). The switch is now two switches, both from P1: (a) a genuinely slack arm, `vq_k32` (5 bits, new training, 10 seeds) chosen so self-play is n.s. vs oracle; (b) the A4 diversity switch: co-carry trained with a single fixed goal position (no task diversity), `vq_k4`, 10 seeds. Probe episodes scale with K (32 · K/4, capped at 128); recovery fraction (aligned − unaligned)/(self − unaligned) is reported alongside the gap; alignment is fitted on probe episodes and evaluated on held-out VAL episodes.
2. **"Nobody has a theorem-derived prediction of when independently trained protocols coincide" is false.** OBL (Hu et al. 2021, 2103.04000) proves convergence to a unique policy with seed cross-play at self-play level; Treutlein et al. (2106.06613) formalise label-free coordination and prove OP + tie-breaking optimal, i.e. the constant relabeling group G.
   **Response (adopted).** The claim is rewritten: OBL and OP/LFC *engineer* uniqueness into the learner (and LFC's relabelings are time-constant, the G of P2); T3 claims task-induced uniqueness of the *optimum* for a standard learner, with rate and diversity as the switches, and the per-context group Ĝ. Both are cited in the landscape and the delta stated.
3. **"Rate pins the semantic partition" has an IB lineage** (Zaslavsky et al. PNAS 2018, 1808.03353; Tucker et al. VQ-VIB 2207.00088; Kharitonov 1905.13687).
   **Response (adopted).** Positioned as the closed-loop / sequential extension: IB results are one-shot, have no learning dynamics and no cross-play; T3's cells are decision-relevant belief regions in a Dec-POMDP.
4. **Unaligned cross-seed failure is known; only aligned recovery is new** (Levy et al. 2502.07552; Kim 2606.10582; Bullard 2010.15896; QED 2103.08067; Hungarian alignment is standard: Li et al. 1511.07543, Git Re-Basin 2209.04836).
   **Response (adopted).** Claimed triple only: aligned recovery + Ĝ > G + switch. Hungarian codeword matching is credited to convergent-learning / re-basin work.
5. **H5 partly done (Lin 2021: biases fail, AE works; Vanneste 2022: ST-DRU never fails) and carries a spine-breaking risk**: AE-grounded or ST-DRU codes may close speaker-listener, turning "self-play does not reach it" into "ungrounded self-play does not".
   **Response (adopted).** H5 is framed as a matched-rate replication of Lin/Vanneste/Eccles against an engineered comparator, and the risk is pre-registered as a headline outcome (H5b): if AE-VQ or ST-DRU reaches ≥ 50% of the engineered gain on `sl`, the paper's claim becomes "ungrounded STE-type self-play does not reach it" and that arm becomes the learned champion for the cross-play study. Tuning fairness: each fix gets a 3-value coefficient sweep on a validation subset of seeds (0–2) before the n = 10 run; the champion got the same.
6. **H7 restates Eccles' positive-listening hypothesis; Rita et al. (2204.12982, 2209.15342) find speaker/listener learning-speed asymmetry matters, partly contradicting "receiver first".**
   **Response (adopted).** H7 is a replication with a new predictor; tested within arena × arm (not pooled, Simpson risk); Rita et al. cited and their speed asymmetry logged (sender vs listener learning-rate ratio is an ablation).

## Statistical fixes adopted
- Cross-play dependence: seed-level cluster bootstrap (resample seeds, rebuild the N × N matrix, recompute the statistic; 2000 resamples), ordered pairs kept, clustered on both roles.
- H1 is an equivalence claim: TOST with margin 0.05 against the mean of the two self-play values; the comparison against the unaligned gap is a separate superiority test.
- H2: Ĝ has |contexts|× the parameters of G, so the alignment is fitted on probe episodes and evaluated on held-out episodes, with a shuffled-context-label null for Ĝ.
- H4: chance = majority class of the (skewed) direction distribution; "≈ within-seed" gets a 0.05 margin.
- H6 dropped (near-tautological given the existing diagnostics).
- Multiplicity: H1 at `vq_k4` is the primary pre-registered test; all others Holm-corrected within family.

## Verdict recorded
Reviewer: revise. All six concerns and the statistical points are addressed in `proposal.md` and `research.yaml` (see the "Novelty checks performed" section).
