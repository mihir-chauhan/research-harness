# Considered but not run as baselines

| candidate | reason |
|---|---|
| Other-Play (Hu et al. 2020, 2003.02979) | Not a communication learner: it assumes the symmetry group is given. It is the natural *improvement* move for the residual gap after relabelling found in setup (it targets orbit-compatibility directly), so it is filed as an improve-phase iteration (bead dialect-r5q, "other-play-style relabelling-invariant training"), not a baseline. |
| Off-belief learning / OBL (Hu et al. 2021) | Needs a belief model over the partner's private state; no channel or rate control; Hanabi-specific code. |
| Population-based / MAPPO-Comm codebases (e.g. TarMAC, CommNet, IC3Net reimplementations) | Continuous or unbounded-rate channels; the matched-rate protocol (identical bits/decision) cannot be imposed without rewriting the channel, at which point they are our DIAL learner with a different trunk. |
| LLM-mediated communication (2024-26) | No rate constraint, not CPU-feasible at n = 10, and the "NL" of this paper is a structured-record proxy by design. |
| Emergent-communication on MPE speaker-listener from Vanneste et al. (original benchmark) | We do not reproduce their original-benchmark numbers: the arenas differ and the compute budget is CPU-only; the ST-DRU port is validated by unit tests and the matched-rate protocol instead (recorded in each baseline.yaml). |
