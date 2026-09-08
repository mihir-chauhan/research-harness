# Scout A (direct prior work, 2015–today)

| Title | Year | Venue | arXiv | Core idea | Limitation vs DIALECT | Code |
|---|---|---|---|---|---|---|
| Communicating Plans, Not Percepts (Hill et al.) | 2025 | NeurIPS-25 WS | 2508.02912 | Learned 1-bit end-to-end channel (A2C) vs engineered 8x8-symbol intention message; learned collapses with grid size (30.8% -> 12.2%), engineered ~97-100% | Channels not bit-matched (1 vs 24 bits); no theory; no sender/receiver localisation | none |
| DDCL: Learning what to say and how precisely | 2025 | arXiv | 2511.01554 | Uniform-noise reparameterised quantiser; bit-length upper bound | Differentiable/CTDE channel; no engineered comparator at matched rate; 4.75 vs 1.81-bit entropy gap unexplained | github.com/AdityaKapoor74/Multi-Agent-Limited-Comms |
| Semantic Rate-Distortion for Bounded MA Comm (Nixon) | 2026 | arXiv | 2604.09521 | Quotient-POMDP alphabet; phase transition below R_crit; Wyner-Ziv converse | One-way; minimum rate not optimal content; no RL; horizon-dependent | github.com/alch3mistdev/semantic-rate-distortion |
| Biases for Emergent Communication (Eccles et al.) | 2019 | NeurIPS | 1912.05676 | Positive-signalling / positive-listening auxiliary losses | Fix, not diagnosis; no rate constraint | none |
| On the Pitfalls of Measuring Emergent Communication (Lowe et al.) | 2019 | AAMAS | 1903.05168 | Speaker-consistency metrics can be positive with zero causal effect | Measurement critique | none |
| Learning to Ground MA Communication with Autoencoders (Lin et al.) | 2021 | NeurIPS | 2110.15349 | AE-grounded messages beat Eccles biases in pixel envs | Continuous; no bandwidth limit | github.com/ToruOwO/marl-ae-comm |
| IMAC (Wang et al.) | 2020 | ICML | 1911.06992 | Bandwidth bound requires low-entropy messages; IB-regularised protocol + scheduler | Continuous Gaussian; no discrete channel | none |
| NDQ (Wang et al.) | 2020 | ICLR | 1910.05366 | MI(message; action) max + entropy min prunes >80% of comm | CTDE value factorisation; comm minimised not rate-fixed | github.com/TonghanWang/NDQ |
| Analysis of Discretization Methods (Vanneste et al.) | 2022 | ALA-22 | 2204.05669 | Benchmarks DRU/ST-Gumbel/STE; some "fail completely" per env | All use cross-agent gradients | none |
| IB + VQ bandwidth-efficient comm (Farooq, Iqbal) | 2026 | ICRA-26 | 2602.02035 | IB + VQ + gating; Pareto success/bandwidth | No engineered comparator; no theory | none |
| SLIM | 2026 | arXiv | 2605.21085 | Normalised bandwidth budget beta; decouples message from policy latent | Reports mild degradation; continuous CTDE | none |
| BVME | 2025 | AAMAS-26 oral | 2512.11179 | KL-regularised Gaussian messages on sparse graphs | Continuous | none |
| Task-Effective Compression over Bit-Budgeted Channels (Mostaani et al.) | 2023 | arXiv cs.IT | 2301.01628 | Action-based state aggregation under bit budget | Centralised receiver | none |
| Common-Information Approximate State Representations (Kao, Subramanian) | 2021 | arXiv | 2110.12603 | DP optimality gap on compressed common/private states | Bound grows with horizon; no channel | none |
| Approximate Information State (Subramanian et al.) | 2020 | JMLR | 2010.08843 | Approximate sufficient statistic with bounded loss | Single-agent | none |
| Fully Independent Communication in MARL (Pina et al.) | 2024 | AAMAS | 2401.15059 | Independent learners without parameter sharing fail to learn comm | No bandwidth limit; failure not localised | none |
| Emergent Communication at Scale (Chaabouni et al.) | 2022 | ICLR | OpenReview AUGBfDIV9rL | Scaling referential games | Not Dec-POMDP control | github.com/google-deepmind/emergent_communication_at_scale |
| VQ-VIB (Tucker et al.) | 2022 | NeurIPS | — | Utility/informativeness/complexity trade-off with VQ | Referential/colour games | github.com/mycal-tucker/vqvib_neurips2022 |
| Low-Bandwidth Communication Emerges Naturally (Grupen et al.) | 2020 | NeurIPS-20 WS | 2011.14890 | Pursuit-evasion as model of animal signalling | Descriptive | none |
| Social Influence as Intrinsic Motivation (Jaques et al.) | 2019 | ICML | 1810.08647 | Channel useless without influence reward | Social dilemmas | none |
| Role of Emergent Comm for Social Learning (Karten et al.) | 2023 | arXiv | 2302.14276 | IB lexicon; notes emergent messages carry "null information" | Heuristic | none |
| GLC (Du et al.) | 2026 | ICLR | — | Discrete AE symbols + LLM grounding + contrastive alignment | Learned-only | — |
| Dec-POMDPs with Inconsistent Beliefs and Limited Communication | 2025 | arXiv | 2512.20778 | Communicate only when belief inconsistency threatens action consistency | Planning; no fixed rate | none |
| Info-Theoretic Meta DP for Signalling and Control of POMDPs | 2026 | arXiv | 2606.17743 | Sufficient statistics for joint signalling + control | Single controller | none |

## Closest works (scout's judgement)
- Hill et al. 2508.02912: the only paper running the learned-vs-engineered contrast; not rate-matched (1 vs 24 bits), A2C, qualitative "why", no theory, workshop, no code. The narrative "emergent fails, engineered works" is there; the rate-matched comparison, theorems and mechanism localisation are not.
- DDCL 2511.01554: closest on the bit-rate axis; CTDE gradients, no engineered comparator, learned code at 2.6x the entropy floor unexplained.
- Nixon 2604.09521: closest theory; one-directional, minimum rate not content, no learned protocols, horizon-dependent.

## Gaps found
- No paper matches bit rate between a learned discrete channel and an engineered symbol.
- No paper localises emergence failure to sender vs receiver across environments.
- No theory of optimal message content in a cooperative Dec-POMDP under a per-step rate constraint.
- Identifiability of optimal protocols up to relabelling not treated anywhere found.
- SLIM reports only marginal degradation under bandwidth (continuous, CTDE): a direct contrast with the RL-discrete failure sharpens the claim.

Tooling: Semantic Scholar 429 throughout; arXiv+OpenAlex worked; `lit repos` empty; stars via GitHub REST.
