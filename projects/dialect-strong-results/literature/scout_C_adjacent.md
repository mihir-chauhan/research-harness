# Scout C (adjacent mechanisms: signalling-game dynamics, discrete-channel gradients, fixes)

| Title | Year | Venue | arXiv | Core idea | Relevance to DIALECT | Code |
|---|---|---|---|---|---|---|
| The Algorithmic Advantage: How RL Generates Rich Communication (Calvano, Possnig, Tolvanen) | 2026 | arXiv econ | 2602.12035 | Tabular Q-learning sender + Bayesian best-responding receiver in Crawford-Sobel cheap talk | Formal: babbling is an unstable rest point of the limiting ODE under aligned preferences; assumes a receiver that already reads messages | none |
| Some dynamics of signaling games (Huttegger, Skyrms, Tarrès, Wagner) | 2014 | PNAS | doi 10.1073/pnas.1400838111 | Replicator/RL dynamics of Lewis games | Formal: unequal priors or >= 3 states give open sets converging to partial pooling where the receiver ignores signals; Lyapunov-stable; mutation ratio threshold decides | — |
| Reinforcement learning in signaling game (Hu, Skyrms, Tarrès) | 2011 | arXiv math.PR | 1103.5818 | Roth-Erev RL in M-state Lewis game | Payoff converges a.s.; pooling graphs reached w.p. > 0 | — |
| The role of forgetting in the evolution and learning of language (Barrett, Zollman) | 2009 | JETAI | — | Forgetting/discounting reinforcement | Forgetting raises escape probability from partial pooling | — |
| Limits and robustness of RL in Lewis signalling games (Catteeuw, Manderick) | 2014 | Connection Science | — | Roth-Erev variants | Basic Roth-Erev converges to signalling only for 2 equiprobable states | — |
| Cheap Talking Algorithms (Condorelli, Furlan) | 2023 | arXiv econ | 2310.07867 | Two memoryless Q-learners in Crawford-Sobel | Tabular RL escapes babbling in one-shot games | github.com/massimilianofurlan/rl_cheap_talk |
| Payoff Information and Learning in Signaling Games (Fudenberg, He) | 2020 | GEB | 1709.01024 | Experimenting senders; RCE | Equilibrium selection by learning; experimentation is the escape | — |
| Biases for Emergent Communication in MARL (Eccles et al.) | 2019 | NeurIPS | 1912.05676 | Positive-signalling + positive-listening losses | Names the exact equilibrium (random speaker, message-independent listener); entropy regularisation worsens it | none |
| On the Pitfalls of Measuring Emergent Communication (Lowe et al.) | 2019 | AAMAS | 1903.05168 | Speaker consistency / instantaneous coordination / causal influence | Names DIALECT's diagnostic case | github.com/facebookresearch/measuring-emergent-comm |
| Cheap Talk Discovery and Utilization in MARL (Lo et al.) | 2023 | ICLR | 2303.10733 | Reward shaping R + beta I(A1;O2) and MI loss on OBL | All baselines at chance because communicative actions yield no immediate reward | none |
| Social Influence as Intrinsic Motivation (Jaques et al.) | 2019 | ICML | 1810.08647 | Reward counterfactual influence on others' actions | Gives the sender gradient only if the listener reacts | github.com/eugenevinitsky/sequential_social_dilemma_games |
| Learning to Ground MA Communication with Autoencoders (Lin et al.) | 2021 | NeurIPS | 2110.15349 | Messages = discrete AE codes of own observation; no task gradient into message | Sidesteps the babbling equilibrium; rl-comm and rl-comm+biases fail in their tasks | github.com/ToruOwO/marl-ae-comm |
| Discretization methods for communication learning (Vanneste et al.) | 2022/23 | ALA / Neural Comp. & Appl. | 2204.05669, 2308.04938 | DRU, STE, GS, ST-GS, ST-DRU on matrix / MPE speaker-listener | STE "has no way to explore the communication space" and fails on speaker-listener; ST-GS fails from eval stochasticity; ST-DRU never fails | none |
| Learning to Communicate with Deep MARL (Foerster et al.) | 2016 | NeurIPS | 1605.06676 | DIAL with DRU: Gaussian noise in training channel, hard threshold at execution | The noise-as-regulariser trick the STE channel lacks | github.com/iassael/learning-to-communicate |
| Communication Learning via Backprop in Discrete Channels with Unknown Noise (Freed et al.) | 2020 | AAAI | — | Stochastic quantization makes the discrete channel an analog channel + noise: unbiased gradients | Alternative to STE/Gumbel bias | — |
| Understanding STE (Yin et al.) | 2019 | ICLR | 1903.05662 | Coarse STE gradient is a descent direction only for well-chosen STE | The STE surrogate can point wrong | — |
| Emergent Quantized Communication (Carmeli, Meir, Belinkov) | 2022 | AAAI 2023 | 2211.02412 | Quantise continuous messages end-to-end | Quantisation beats Gumbel/RL in dense-supervised referential games | none |
| Entropy Minimization in Emergent Languages (Kharitonov et al.) | 2020 | ICML | 1905.13687 | Emergent codes minimise I(input; message), amplified by discreteness | Explains the sender-uninformative arena | github.com/facebookresearch/EGG |
| VQ-VIB (Tucker et al.) | 2022 | NeurIPS | — | VQ messages with IB objective; informativeness term | Drop-in for the VQ channel | github.com/mycal-tucker/vqvib_neurips2022 |
| NDQ (Wang et al.) | 2020 | ICLR | 1910.05366 | Max I(action; message), min entropy | IB regularisers per step | github.com/TonghanWang/NDQ |
| Catalytic Role of Noise (Kucinski et al.) | 2021 | NeurIPS | 2111.06464 | Inductive biases needed; channel noise promotes compositionality | Noise is a lever | — |
| Emergence of Communication with Consistent Speakers (Bogin, Geva, Berant) | 2018 | EmeCom@NeurIPS | 1809.00549 | Force speaker consistency early | Stabilising the speaker first restores emergence | — |
| Reward-Independent Messaging (Yoshida, Taniguchi) | 2025 | arXiv | 2505.21985 | Messages tied to state inference (collective predictive coding) | Communication learned without sender reward | none |

## Closest works (scout's judgement)
- Calvano et al. 2026: cleanest formal escape result (babbling unstable under aligned preferences) but assumes a reading receiver; DIALECT's listener-blind arena violates the assumption; no function approximation, STE or delayed payoff.
- Huttegger et al. 2014 + Hu et al. 2011 + Barrett & Zollman 2009: theory of when discovery happens in one-shot games (partial pooling with a signal-ignoring receiver is Lyapunov-stable for >= 3 states or unequal priors; mutation/forgetting thresholds decide). No neural/STE analysis.
- Eccles et al. 2019: states the exact equilibrium; drop-in losses; evaluated with RIAL-style policy-gradient messages.
- Lo et al. 2023: every baseline at chance because communicative actions have no immediate reward; MI shaping on OBL.
- Lin et al. 2021: removes the task gradient from the message; AE codes informative from step 0.

## Gaps found
- No analysis of babbling-equilibrium escape for STE/Gumbel/VQ differentiable channels with delayed reward; formal results are tabular/replicator only.
- The dense-shaping-restores-continuous-but-not-discrete asymmetry is unreported; nearest explanations: Vanneste's STE "no exploration" and Kharitonov's discreteness-amplified entropy minimisation.
- Untried transplants: DRU/ST-DRU noise in the channel, Freed's stochastic quantisation, positive-listening loss, influence / I(A1;O2) shaping, AE-grounded VQ codes, forgetting of sender statistics.
- Prior-art risk: none already does per-step visibility vs one-shot terminal payoff as the determinant of emergence; Lo 2023 and Eccles 2019 identify the same equilibrium and must be cited.

Tooling: Semantic Scholar 429 throughout; `rh lit repos` empty with --since; gh not installed.
