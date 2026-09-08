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
| Communicating Plans, Not Percepts (Hill et al., 2508.02912) [hill2025plans] | 2025 | NeurIPS-25 WS | learned 1-bit A2C channel collapses with grid size; engineered intention message stays ~100% | not rate-matched (1 vs 24 bits); no theory; no sender/receiver localisation; no code | — |
| DDCL (Kapoor et al., 2511.01554) | 2025 | arXiv | reparameterised quantiser with differentiable bit cost; plug-in on IC3Net/TarMAC/MAGIC/MAPPO | CTDE gradients through the channel; no engineered comparator; learned code 2.6x entropy floor unexplained | github.com/AdityaKapoor74/Multi-Agent-Limited-Comms |
| Semantic rate-distortion (Nixon, 2604.09521) [nixon2026semantic] | 2026 | arXiv cs.IT | rate threshold R_crit for intent-preserving one-way comm; Wyner-Ziv converse | one-way; minimum rate not content; horizon-dependent; no learned protocols | github.com/alch3mistdev/semantic-rate-distortion |
| Biases for emergent communication (Eccles et al., 1912.05676) | 2019 | NeurIPS | positive-signalling / positive-listening auxiliary losses | a fix, not a diagnosis; no rate constraint | — |
| Pitfalls of measuring emergent communication (Lowe et al., 1903.05168) | 2019 | AAMAS | speaker consistency can be high with zero causal effect on the listener | measurement critique; matrix games | — |
| Autoencoder-grounded communication (Lin et al., 2110.15349) | 2021 | NeurIPS | ground messages in the sender's observation without listener gradient | continuous; no bandwidth limit | github.com/ToruOwO/marl-ae-comm |
| IMAC (Wang et al., 1911.06992) [wang2020imac] | 2020 | ICML | bandwidth bound needs low-entropy messages; IB-regularised protocol | continuous Gaussian; no discrete channel; no failure analysis | — |
| NDQ (Wang et al., 1910.05366) | 2020 | ICLR | maximise I(message; action), minimise entropy; prune >80% of comm | CTDE value factorisation; comm minimised, not rate-fixed | github.com/TonghanWang/NDQ |
| Discretisation methods for emergent comm (Vanneste et al., 2204.05669) | 2022 | ALA-22 | benchmarks DRU / ST-Gumbel / STE; some fail completely per env | all use cross-agent gradients; no theory | — |
| IB + VQ bandwidth-efficient MARL (Farooq & Iqbal, 2602.02035) [farooq2026ibvq] | 2026 | ICRA-26 | IB + VQ + gating; success/bandwidth Pareto | learned only; no engineered comparator | — |
| SLIM (2605.21085) | 2026 | arXiv | normalised bandwidth metric beta; comm pathway decoupled from policy | continuous; reports mild degradation; no discrete-RL channel | github.com/orailix/Decoupling-Communication-from-Policy |
| BVME (2512.11179) | 2025 | AAMAS-26 oral | KL-regularised Gaussian messages on coordination graphs | continuous; dimensions not bits | — |
| GLC (Du et al., ICLR 2026) | 2026 | ICLR | discrete AE symbols + LLM-grounded semantics + contrastive inter-agent alignment | needs LLM anchors; learned only; no rate theory | — |
| LangGround (Li et al., 2409.17348) [li2024langground] | 2024 | NeurIPS | supervise MARL comm toward LLM embeddings; ad-hoc teammates | interpretability by supervision; no bit budget | github.com/romanlee6/langground |
| Thought Communication (Zheng et al., 2510.20733) [zheng2025thought] | 2025 | NeurIPS spotlight | identifiability of shared/private latent thoughts | LLM latent setting; no rate; no Dec-POMDP | — |
| Other-Play (Hu et al., 2003.02979) [hu2020otherplay] | 2020 | ICML | break known symmetries for zero-shot coordination | symmetries assumed given; no channel; no rate | — |
| QED (Bullard et al., 2103.08067) [bullard2021qed] | 2021 | arXiv | message cost breaks symmetry to a unique ZSC policy in referential games | destroys the symmetry rather than predicting when the optimum is one orbit; no Dec-POMDP | — |
| Is inter-seed cross-play enough? (2608.03644) | 2026 | arXiv | cross-implementation cross-play for Other-Play | no communication | — |
| Cross-environment cooperation (2504.12714) | 2025 | ICML | one partner across procedurally generated envs; ZSC with humans | implicit coordination, no messages | — |
| Fully independent communication in MARL (Pina et al., 2401.15059) | 2024 | AAMAS | independent learners without parameter sharing fail to learn comm | no bandwidth limit; failure not localised | — |
| VQEL (Samiei et al., 2503.04940) [samiei2025vqel] | 2025 | arXiv | internal VQ codebook for self-play discrete EC | referential game | — |
| VQ-VIB (Tucker et al., NeurIPS 2022) | 2022 | NeurIPS | utility/informativeness/complexity trade-off with VQ | referential/colour games | github.com/mycal-tucker/vqvib_neurips2022 |
| Emergent communication at scale (Chaabouni et al., ICLR 2022) | 2022 | ICLR | scaling referential games (data, tasks, population) | not Dec-POMDP control | github.com/google-deepmind/emergent_communication_at_scale |
| Common-information approximate state representations (Kao & Subramanian, 2110.12603) | 2021 | arXiv | DP optimality gap on compressed common/private states | bound grows with horizon; no channel | — |
| Do latent channels actually communicate? (Zhang & Emu, 2607.26773) [zhang2026causal] | 2026 | arXiv | causal audit of LLM latent channels via message replacement | LLM only; motivates receiver-sensitivity diagnostics | — |
| Shared spatial memory through predictive coding (2511.04235) | 2025 | arXiv | success degrades 73.5 -> 64.4% from 128 to 4 bits/step | bandwidth curve only | — |
| MUTE (2607.03473) | 2026 | arXiv | counterfactual message value; unlearn low-value messages | prunes an unconstrained protocol | — |
| The Five Ws of MA communication (2602.11583) | 2026 | TMLR | survey (who/whom/when/what/why) | survey | — |
| Signalling-game dynamics (Huttegger, Skyrms, Tarrès & Wagner, PNAS 2014; Hu, Skyrms & Tarrès 1103.5818; Barrett & Zollman 2009) | 2009–14 | PNAS / math.PR / JETAI | replicator and Roth–Erev dynamics of Lewis games: partial pooling with a signal-ignoring receiver is Lyapunov-stable for ≥ 3 states or unequal priors; forgetting raises escape probability | tabular one-shot games; no function approximation, no straight-through channel, no delayed payoff | — |
| The Algorithmic Advantage (Calvano, Possnig & Tolvanen, 2602.12035) | 2026 | arXiv econ | babbling is an unstable rest point of the Q-learning ODE under aligned preferences | assumes a Bayesian receiver that already reads messages; tabular | — |
| Cheap talk discovery and utilization (Lo et al., 2303.10733) | 2023 | ICLR | reward shaping with I(A¹;O²) so the sender is paid for reaching states where its actions change the receiver's observation; all baselines at chance | needs OBL; no differentiable channel; no rate | — |
| DIAL with DRU (Foerster et al., 1605.06676) | 2016 | NeurIPS | Gaussian noise in the training channel, hard threshold at execution | noise-regularised discrete unit our STE/VQ/Gumbel arms lack; Vanneste et al. report ST-DRU "never fails" on speaker-listener | github.com/iassael/learning-to-communicate |
| Stochastic quantisation with unbiased gradients (Freed et al., AAAI 2020) | 2020 | AAAI | discrete channel = analog channel + additive noise | alternative backward map; no rate theory | — |
| Entropy minimisation in emergent languages (Kharitonov et al., 1905.13687) | 2020 | ICML | emergent codes minimise I(input; message), amplified by discreteness | explains a sender-uninformative arena; referential games | github.com/facebookresearch/EGG |
| Social influence (Jaques et al., 1810.08647) | 2019 | ICML | reward the sender for counterfactual influence on others' actions | needs a listener model; social dilemmas | github.com/eugenevinitsky/sequential_social_dilemma_games |

Full scout reports with tooling notes: `literature/scout_A_direct.md`, `literature/scout_B_last24mo.md`, `literature/scout_C_adjacent.md`; raw candidates in `literature/candidates.jsonl`. DIALECT's own 26-row positioning table with a THREATS audit is in the code repo (`paper/related_work.md`).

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
2. **The failure is diagnosed but not stress-tested against the field's fixes, and not
   connected to the one theory that exists for it.** The discovery failure on one-shot-payoff
   tasks is established with one learner (PPO + DIAL through VQ or Gumbel). The
   signalling-game literature already proves, for tabular one-shot games, that partial pooling
   with a signal-ignoring receiver is a Lyapunov-stable rest point of the learning dynamics
   for ≥ 3 states (Huttegger et al. 2014) and that babbling is unstable only when the receiver
   already best-responds (Calvano et al. 2026); Eccles et al. (2019) and Lo et al. (2023) name
   the same equilibrium in deep MARL and propose remedies. Reviewers will ask (a) whether the
   remedies — DRU/ST-DRU noise in the channel (Vanneste et al. report it "never fails" on
   MPE speaker-listener), positive-signalling / positive-listening biases, autoencoder
   grounding, an information-bottleneck term — change the picture at *matched rate*, and (b)
   whether the "which side fails" dichotomy is what the dynamics theory predicts. Both are
   answerable in the same stack at n = 10 within budget, and (b) makes the theory–experiment
   coupling the reviewer asked for.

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
| H5 | The field's fixes (DRU/ST-DRU channel, RIAL, positive-signalling/listening biases, autoencoder grounding, IB regulariser) do not close the learned-vs-engineered gap at matched rate on one-shot-payoff arenas | fixes_sl, fixes_bm, fixes_fv | val_success vs engineered, paired | every fix < 50% of the engineered gain on speaker-listener and bimanual (pre-registered; a fix that reaches ≥ 50% is reported as such and becomes the new learned champion) |
| H5a | Noise-regularised discretisation (DRU / ST-DRU, Vanneste et al. 2022) is the exception *only under dense reward*: on `sls` (dense shaping) a K = 6 DRU channel leaves silence by ≥ 50% of the engineered gain, where STE-type VQ/categorical did not; on `sl` (terminal reward) it stays below 50% | fixes_sl, fixes_sls | val_success vs engineered, paired | both halves hold ⟹ the STE-vs-noise distinction explains Vanneste's result and the terminal-payoff structure explains ours; if DRU also solves `sl`, the discovery-failure claim narrows to STE-type units and is reported that way |
| H7 | Dynamics prediction: emergence occurs iff the receiver's message-sensitivity grows before the sender's code collapses; early-training receiver TV (first 10% of updates) predicts final success across arenas and arms | dyn_all | early receiver TV vs final success, per run | rank correlation > 0.5 over ≥ 60 runs, and co-carry vs one-shot arenas separate on early TV |
| H6 | T1 rate tax: learned co-carry codes carry information that is not advantage-sufficient | diag_cc | I(msg; non-symbol state) | > 0 for learned, ≈ 0 for engineered |

## Planned baselines
| Name | Year | Why it is the right comparison | Repo |
|---|---|---|---|
| DIAL (differentiable comm, current trainer) | 2016 | the champion learner; every result so far | in-repo (`macrlwlc/training/ppo.py`) |
| DIAL with DRU / ST-DRU (Foerster et al. 2016; Vanneste et al. 2022) | 2016/22 | noise-regularised discrete unit; the one discretisation reported never to fail on speaker-listener | in-repo channel variant |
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
