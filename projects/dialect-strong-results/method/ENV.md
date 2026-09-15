# Environment

- Code: DIALECT repo `/home/mihir/Data/DIALECT` (GitHub `mihir-chauhan/DIALECT`, branch `main`); the
  harness wrapper `method/train.py` shells out to it and reports metrics from its summary JSONs.
- Python: the repo venv `.venv/bin/python` (`python` is not on PATH); pinned in `requirements.lock`
  (`pip freeze` of that venv). JAX CPU build; `JAX_PLATFORMS=cpu` is set by the wrapper.
- Hardware: 48-core host shared with HEROIC jobs. **No GPU**: GPU0 is reserved for the user, GPU1 is
  occupied by HEROIC. Keep ≤ ~12 concurrent training processes.
- Wall time (CPU, one process): co-carry 1.5M steps ≈ 25 min; speaker-listener 2M ≈ 35 min;
  bimanual 1.5M ≈ 25 min; mission fv_h48d8 2.5M ≈ 2 h. Cross-play study (10 seeds, 128 probes,
  7 alignment modes, 2000 bootstrap) ≈ 15 min.
- Results of record live in the DIALECT tree: `results/arenas/runs/*.json`, `results/commgap/runs/*.json`,
  `results/crossplay/*.json`; the registry (`results/runs.jsonl` here) mirrors the reported numbers.
- Entry points: `python -m macrlwlc.training.baselines` (training arms), `scripts/engineered_probe.py`
  (engineered receiver-only control), `python -m macrlwlc.analysis.arena_crossplay` (cross-play).
- Seeds: 0–9 (n = 10) for every reported arm; VAL keys frozen in `macrlwlc.training.eval_suites`
  (probe keys for alignment use a disjoint PRNG family, base 1_000_000).
