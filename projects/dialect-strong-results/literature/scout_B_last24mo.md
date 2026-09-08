# Scout B (last 24 months, 2024-09 to 2026-09): SOTA in bandwidth-limited emergent communication, ZSC, protocol interpretability

| # | Title | Year | Venue | arXiv | Core idea | Limitation vs DIALECT | Code |
|---|---|---|---|---|---|---|---|
| 1 | DDCL: Learning what to say and how precisely (SOTA) | 2025 | arXiv | 2511.01554 | Stochastic quantization + differentiable bit-cost penalty; plug-in on IC3Net/TarMAC/MAGIC/MAPPO; >10x bandwidth cut | Only STE baselines; no optimal-content theory; reports graceful degradation, not non-discovery | github.com/AdityaKapoor74/Multi-Agent-Limited-Comms |
| 2 | BVME: Bandwidth-constrained Variational Message Encoding (SOTA) | 2025 | AAMAS 2026 oral | 2512.11179 | Gaussian-posterior messages + KL prior on coordination graphs; 67-83% fewer dims | Continuous; "dimensions" not bits; no theory | — |
| 3 | SLIM: Decoupling Communication from Policy | 2026 | arXiv | 2605.21085 | Normalized bandwidth metric beta; separate comm pathway | Continuous; no failure-mode analysis | github.com/orailix/Decoupling-Communication-from-Policy |
| 4 | GLC: Efficient and Interpretable MA Communication (SOTA) | 2026 | ICLR 2026 | OpenReview a3CUE06G5Y | Discrete autoencoder symbols + LLM-grounded semantics + contrastive alignment | Needs LLM anchors; no rate theory | — |
| 5 | LangGround (SOTA) | 2024 | NeurIPS 2024 | 2409.17348 | Ground MARL comm in LLM embeddings; zero-shot ad-hoc teammates | Interpretability by supervision; no bit budget | github.com/romanlee6/langground |
| 6 | Engineered over Emergent Communication / Plans not Percepts (PRIOR-ART RISK) | 2025 | NeurIPS 2025 WS | 2508.02912 | 1-bit learned comm (REINFORCE) fails at scale vs engineered intention message | Bit-rates NOT matched; no theory; no code | — |
| 7 | Shared Spatial Memory Through Predictive Coding | 2025 | arXiv | 2511.04235 | Predictive-coding comm; success 73.5->64.4% as budget 128->4 bits/step | Bandwidth curve only | — |
| 8 | Semantic Rate-Distortion for Bounded MA Communication | 2026 | arXiv cs.IT | 2604.09521 | Quotient-POMDP alphabets; phase transition below R_crit; Wyner-Ziv converse | One-way, no RL, horizon-dependent; no identifiability | github.com/alch3mistdev/semantic-rate-distortion |
| 9 | MUTE: Return-Preserving Communication Unlearning | 2026 | arXiv | 2607.03473 | Counterfactual message value; unlearn low-value messages | Prunes unconstrained protocol | — |
| 10 | Thought Communication in Multiagent Collaboration | 2025 | NeurIPS 2025 spotlight | 2510.20733 | Identifiability of shared/private latent thoughts | LLM latent; no bit rate, no Dec-POMDP | — |
| 11 | Probing Dec-POMDP Reasoning in Cooperative MARL | 2026 | AAMAS 2026 | 2602.20804 | Reactive policies match memory agents across 37 scenarios | No channel | — |
| 12 | SCALE-COMM | 2026 | IEEE IV 2026 | 2605.27532 | Contrastive latent messages decoupled from policy | Continuous; robotics-specific | — |
| 13 | Info-Entropy Efficiency Index | 2026 | arXiv | 2606.07200 | Message entropy / performance ratio | Metric only | — |
| 14 | Formal Verification of Learned MA Communication via DT distillation | 2026 | IROS 2026 | 2606.19632 | Distill comm policies to decision trees; PRISM | Post-hoc; no channel constraint | — |
| 15 | Noisy ZSC | 2024 | arXiv | 2411.04976 | ZSC when the Dec-POMDP is not common knowledge | No explicit channel | — |
| 16 | Cross-environment Cooperation (SOTA ZSC) | 2025 | ICML 2025 | 2504.12714 | One partner across billions of procedural envs; ZSC with humans | No messages | kjha02.github.io |
| 17 | Is Inter-Seed Cross-Play Enough? | 2026 | arXiv | 2608.03644 | Cross-implementation cross-play for Other-Play | No communication | — |
| 18 | LatentMAS (SOTA LLM) | 2025 | ICML 2026 spotlight | 2511.20639 | Training-free latent collaboration via shared KV memory | No rate limit; not RL | github.com/Gen-Verse/LatentMAS |
| 19 | Interlat | 2025 | ACL 2026 | 2511.09149 | Hidden-state exchange; compression | No discrete channel | github.com/XiaoDu-flying/Interlat |
| 20 | Do Latent Channels Actually Communicate? | 2026 | arXiv | 2607.26773 | Causal audit via message replacement | LLM only; complementary | — |
| 21 | Orthogonal BackFill | 2026 | arXiv | 2604.13349 | Keep 10-20% of KV; 4.7x bandwidth cut | LLM KV relay | github.com/markli404/When-Less-Latent-Leads-to-Better-Relay |
| 22 | Searching for the Most Human-like Emergent Language | 2025 | EMNLP 2025 | 2510.03467 | HPO on XferBench; entropy predicts transfer | Signalling game only | github.com/brendon-boldt/xferbench |
| 23 | VQEL | 2025 | arXiv | 2503.04940 | Internal VQ codebook for self-play discrete EC | Referential game | — |
| 24 | MARL-CPC | 2025 | arXiv | 2505.21985 | Messages tied to state inference (collective predictive coding) | No bandwidth limit | — |
| 25 | The Five Ws of MA Communication (survey) | 2026 | TMLR 2026 | 2602.11583 | Who/whom/when/what/why survey | Survey | — |

Also: AgentComm-Bench (2603.20285), Emergent Language survey (2409.02645), Shaping Shared Languages (2503.04395).

## Closest works (scout's judgement)
- DDCL (2511.01554): the direct baseline for a discrete channel at a bit budget; smooth trade-off framing, no non-discovery claim, no theory.
- Engineered over Emergent (2508.02912): closest to the headline experiment; comparison not rate-matched (engineered message an unquantified vector); no theory. Cite and state the confound.
- Semantic RD (2604.09521): closest theory; one-way, horizon-dependent bounds, no identifiability.
- Thought Communication (2510.20733): identifiability in LLM latent setting; reviewers will ask how T3 relates.
- SLIM (2605.21085): bandwidth metric beta; continuous, empirical.

## Gaps found
- No 2024-26 paper matches emergent vs engineered channels at equal bit-rate.
- No horizon-free bound on compression loss (2604.09521 scales with T).
- Identifiability of optimal protocols only in the LLM latent setting, not Dec-POMDPs.
- Causal "does the receiver use the message" audits exist for LLM channels only.
- Reviewer-expected comparisons: DDCL, BVME, GLC, LangGround (comm); CEC/Other-Play (ZSC); LatentMAS (LLM latent).

Tooling: Semantic Scholar 429 throughout; arXiv+OpenAlex worked; `rh lit repos` empty; citations worked for 2504.12714 and 2409.02645.
