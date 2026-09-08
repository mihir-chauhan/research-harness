# Literature landscape (from the novelty phase)

Merged from three scouts (direct prior work; last 24 months; adjacent mechanisms) plus DIALECT's existing positioning table. Notes on the five works read in full are in `closest_works.md`.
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

