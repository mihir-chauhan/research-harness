# Number integrity

The rule: a paper reports only what a run the harness executed has logged. Nobody types a
result: not the revision pipeline, not the user through the seed or the notes, not a prompt.

This document says exactly what is enforced, by which code, and where the enforcement stops.

| Layer | Code | What it does |
|---|---|---|
| Run records | `rh/registry.py` (`run_and_log`, `verify_row`) | every `rh run` row carries hashes of the code, the log and the metrics file |
| Number tracing | `rh/numbers.py` (`trace`), `rh numbers` | every numeric literal in the paper is matched to a recorded value, or reported as untraced |
| Recorded-value macros | `rh/numbers.py` (`values_tex`), `rh values`, `rh paper build` | `\rhval{key}` prints a recorded value; the file is rewritten from the registry at every build |
| Harness gate | `rh/checks.py` (`integrity`), `rh check` | untraced numbers, hand-logged rows and inconsistent run records are hard fails |
| Platform re-check | `rhweb/pipeline.py` (`check_integrity`, `reexecute_runs`, `verify_workspace`) | the same checks, done by the platform, plus re-execution of a sample of runs; required to finish a study and to publish |

## 1. Run records

`rh run ... --metrics-file M -- <command>` executes the command and appends one row to
`results/runs.jsonl`. Since provenance schema 2 the row records, in `provenance`:

| Field | Content |
|---|---|
| `schema` | `2` |
| `command` | the command that ran; absolute paths into the project are rewritten relative to `cwd`, so the command runs from a copy of the project |
| `cwd`, `log`, `metrics_file` | relative to the project root (absolute only when outside the project) |
| `code_sha256` | one SHA-256 over the sorted relative paths and contents of the files under `method/` and `experiments/` when the run started (without `__pycache__`, caches, `.pyc`, files over 4 MB) |
| `log_sha256` | SHA-256 of the log. The log ends with `# rh metrics: {...}`: the metrics that were read, so the committed log alone shows the row's values |
| `metrics_sha256` | SHA-256 of the metrics file after the run |
| `executable`, `env` | the interpreter a bare command name resolved to; the thread-count variables that were set |

`registry.verify_row(project_root, row)` returns what does not hold for a row:

- no command (the row was logged by hand);
- the log is missing, or its hash differs from `log_sha256`;
- the metrics in the row differ from the `# rh metrics:` line of the log;
- the metrics file exists and its hash differs from `metrics_sha256`, or its values differ from
  the row (the file is compared only with the last run that wrote it; `results/raw/` is usually
  not committed, and a missing metrics file is not a problem: the log stands in);
- no code hash, no log hash, or metrics without a metrics file.

Rows written before this change have no `schema` and are **legacy**: the only things that can
be checked are that they name a command and that their log file exists (an absolute log path of
a repository that has moved is looked up below the project's `results/`). If the log of such a
row does end with a `# rh metrics:` line, the row's metrics must agree with it.

`rh log` still exists. Its rows are marked `provenance.hand_logged` (whatever `--command`
says) and cannot back a paper. `rh log --from-run <run_id> --group G` is the one exception: it
lists an existing run in another group by copying its metrics and provenance from the registry
(same system, task and seed), so the method's rows can appear in an ablation table without
anyone typing a number.

`code_sha256` is recorded, not gated: code legitimately changes between runs. It tells a
reviewer which rows ran on the same code and whether the published tree is the code that ran.

## 2. Traced numbers

`rh numbers` (and `numbers.trace(pp)`) reads every `.tex` file under `paper/` (the sections, the
body of `main.tex`) and every file they `\input` or `\include`, wherever it lies: the generated
tables in `paper/generated/` that the paper uses, and files outside `paper/`. Not read:
`sections/title.tex`, `sections/author.tex`, `generated/values.tex`, the preamble of `main.tex`,
and generated tables the paper does not input.

**Checked literals.** A number is checked when it has a decimal point (`0.873`), is followed by
`\%` (`5\%`), is written in scientific notation (`1e-3`, `3.2\times10^{-4}`, a bare `10^{-6}`
with exponent of 3 or more), or is an integer of three or more digits (`512`, `12,500`).

**Not checked.**

- integers below 100 without a decimal point or percent sign;
- bare four-digit integers from 1900 to 2100 (years);
- comments; the arguments of `\cite...`, `\ref`, `\eqref`, `\autoref`, `\cref`, `\label`,
  `\input`, `\include`, `\includegraphics`, `\url`, `\href`, `\bibliography`; the bibliography;
- layout: lengths (`0.5em`, `2pt`, `0.9\columnwidth`), `\vspace`, `\hspace`, `\resizebox`,
  `\scalebox`, `\setlength`, column specifications, `\multicolumn` counts, float placement;
- digits that are part of a name: directly after letters or an underscore (`cond1000`, `v2`,
  `x_100`), an integer after a letter and a hyphen (`CIFAR-100`), version strings with two dots
  (`0.29.1`). Letters of a control word do not count: `\pm0.02` is checked.

**Sources.** A literal is traced when a recorded value matches it. Everything is computed from
`results/runs.jsonl` and `research.yaml` at trace time; no generated file is trusted.

| `source.type` | Recorded value |
|---|---|
| `aggregate` | mean, std, min, max, median, n, bootstrap CI bound per (group, system, task, metric), computed by `rh/stats.py` `aggregate` as `rh agg` and `rh table` do; the same per value of a config key that varies inside one (group, system, task) (sweeps) |
| `run` | one metric of one logged run with status ok |
| `compare` | delta, relative delta, ratio, Welch and paired p-value, Cohen's d against the reference system. A `results/tables/compare_<group>_<metric>.csv` says which comparison was made; the statistics are recomputed, not read from the CSV |
| `config` | a number in a run's `config`, or a numeric token of a run's command (`--lr 0.02`, `--steps=400`) |
| `count` | number of runs, failed runs, seeds, systems, tasks, overall and per group |
| `constant` | a declared setup constant (below) |

When several records match, the order of preference is the order of the table: a result before
a setting before a constant. The trace records the chosen source (`group`, `system`, `task`,
`metric`, `stat`, `run_ids`, `value`) and, when more than one record matched, how many
(`candidates`).

**Matching.** The literal's magnitude is compared with the recorded value's magnitude at the
literal's own precision: the value must lie within half a unit of the literal's last digit
(inclusive, so a tie may be rounded either way). `0.87` matches 0.8745; `0.88` does not. A
fraction may be written as a percentage (0.873 as `87.3\%` or `87.3`). `50k` and `1.2M` also
match the value times 10^3 / 10^6. `12,500` and `12{,}500` are one number.

**`\rhval{key}`.** `rh values` writes `paper/generated/values.tex`, which defines one macro per
recorded value; `rh values --list [--group G]` prints the keys:

```
<group>/<system>/<task>/<metric>/mean|std|min|max|median|n|ci_lo|ci_hi
<group>/<system>@<param>=<value>/<task>/<metric>/mean|...        one value of a swept setting
run/<run_id>/<metric>
cmp/<group>/<system>/<task>/<metric>/delta|rel_delta|ratio|inv_ratio|welch_p|paired_p|cohen_d
count/runs, count/<group>/runs|seeds|systems|tasks, const/<name>
```

Key parts are lower-cased slugs. A suffix selects the format: `key:2` (two decimals),
`key:pct1` (times 100, one decimal), `key:sci2`; without one, four significant digits. Formatted
variants are defined for the keys the paper uses. `rh paper build` rewrites `values.tex` from
the registry before compiling (a values file edited by hand is overwritten), and adds the
`\input` line to a `main.tex` created before the macro existed. An unknown key expands to the
undefined control sequence `\rhvalUnknownKey` and the build fails. The tracer treats
`\rhval{key}` as traced when the key exists and as untraced when it does not.

**Constants.** `rh const add <name> <value> --why "..."` appends `{name, value, why}` to
`research.yaml: constants`. A constant is a fact of the setup that no run records (a grid size,
a step count, a physical constant, a library version). The command refuses a name that is the
name of a metric and an empty reason. The list is in `number_trace.json` and in the integrity
report, for the reviewers.

Output: `paper/number_trace.json`

```
{"numbers":  [{"section", "literal", "context", "source": {"type", "group", "system", "task", "metric", "stat", "run_ids", "value", ...}}],
 "untraced": [{"section", "literal", "context"}],
 "constants": [{"name", "value", "why"}],
 "summary":  {"checked", "traced", "untraced", "by_type", "files", "ok"}}
```

## 3. The gate in the harness

`rh check` (quick and full profile) fails hard on:

- **untraced numbers**: any entry in `untraced`. This replaces the old warning "numbers in prose
  not found in any table or run";
- **hand-logged results**: an ok row without a command (`rh log`) in a group the paper uses. A
  group is used when it is `main`, when a traced number comes from it, or when its name appears
  in an `\input`, `\includegraphics` or `\rhval` argument;
- **run records**: any schema-2 row for which `verify_row` reports a problem, and any legacy row
  of a used group whose log is missing.

## 4. The platform's re-check

`verify_workspace` runs after the agent finishes and again at Publish. It adds

```
out["integrity"] = {"traced": n, "untraced": [...], "run_problems": [...], "hand_logged": [...],
                    "reexecuted": [{"run_id", "system", "task", "seed", "metric", "logged", "rerun", "match"}],
                    "constants": [...], "by_type": {...}, "nondeterministic_metrics": [...], "ok": bool}
```

`passed` requires `integrity["ok"]`, and the reasons are the first entries of `reasons` (they
are what the person sees and what a rerun of the agent is told). The platform writes
`paper/number_trace.json` and `results/integrity_report.json` into the workspace; both are
committed with the verification report and are part of the published source snapshot.

The paper is compiled by the platform first (`rh paper build`), so `values.tex` is the one the
registry produces at that moment. The tables in `paper/generated/` are copies of
`results/tables/*.tex`, which the agent can write: they are not regenerated by the platform, they
are read by the tracer like any other source file (a cell that is not a recorded value is
untraced; a cell swapped for a different recorded value is for the reviewers to catch).

**Re-execution.** The platform runs logged commands again and compares the metrics.

- How many: `RH_REEXEC_RUNS` (default 2; 0 disables).
- Which: first one row of the study's own method in group `main`, then one baseline row in
  `main`, then any other ok row. Each is drawn from the cheapest candidates (recorded duration
  within twice the cheapest, or 5 s of it) by a generator seeded with SHA-256 of
  `results/runs.jsonl` and the workspace HEAD. The same tree gives the same sample; the sample
  at Publish differs from the one after the run because HEAD has moved.
- How: the workspace is copied without `.git` and `.venv` to a temporary directory. The
  recorded command runs there with the recorded working directory, behind the signal guard, in
  its own session, with the server's secrets removed from the environment, for at most
  max(60 s, 5 x recorded duration); on timeout the process tree is stopped. The metrics file
  the original run wrote is deleted from the copy first, so only a file the new run writes can
  be read.
- Comparison: every metric of the row against the new value, equal within 1e-6 relative or
  1e-9 absolute (NaN equals NaN). A metric declared `nondeterministic: true` in `research.yaml`
  (meant for wall-clock time and throughput) is not compared: its row carries `"match": null`
  and `"skipped"`, it is never counted as reproduced, and the declared metrics are listed in the
  report, on the paper's public record and in the reviewers' prompt. The study's primary metric
  cannot be declared this way (the gate fails), and a run whose metrics are all declared this
  way fails re-execution.
- Failing: a metric that differs, a command that exits non-zero, times out, writes no metrics,
  or cannot be run in isolation (working directory or metrics file outside the project) fails
  the gate with the run id and the reason.

Legacy rows are re-executed too: their absolute paths are pointed at the copy and the metrics
file is the JSON/CSV path in the command.

## 5. What the author is told

`rhweb/agent/prompts/quick_study.md`, rule 1: every reported number comes from `\rhval{...}`
or a generated table; a number the tracer cannot trace blocks the paper; derived numbers are
computed by a script run through `rh run`; setup constants are declared with `rh const add`;
a number stated as a result in the seed or the user's notes is a claim to test, never a number
to report; runs must give the same metrics when repeated.

Users have no input that reaches the registry or the paper text: the seed, the answers and the
notes go to the agent as text, and anything the agent writes from them goes through the same
tracer.

## 6. Limits

These are the things the deterministic machinery does not establish.

1. **The agent is not file-confined (issue #2).** It runs with write access to its whole
   workspace, so it can write `results/runs.jsonl`, the logs and the metrics files directly. A
   forged run record that is consistent with a forged log (row, `# rh metrics:` line, metrics
   file and all three hashes edited to agree) passes `verify_row`, the tracer and `rh check`.
   The hashes detect accidental and careless edits, not a deliberate, consistent forgery.
   **Only re-execution catches that, and re-execution samples**: with the default of 2 runs, a
   forged row that is not drawn is not caught. The sample is also deterministic in the tree, so
   an agent that knows this document can compute which rows will be drawn. Raising
   `RH_REEXEC_RUNS` to the number of runs re-executes everything, at the cost of repeating the
   study's compute. Closing this properly needs the registry and logs to be written where the
   agent cannot write (issue #2), not more checks of files it controls.
2. **Re-execution proves reproduction, not measurement.** It shows that the published code
   outputs the logged value. A script that prints a constant reproduces perfectly. Whether the
   code measures what the paper says is for the review panel, which reads the code.
3. **A traced number is a value match, not a meaning match.** The tracer shows that some
   recorded value equals the literal at its precision. It does not check that the sentence
   attributes it to the right system, task or metric. Short literals (`5\%`, `0.9`) match many
   records (`candidates` in the trace says how many). `\rhval` keys do not have this problem.
   The trace is published so that the reviewers can check each attribution.
4. **Constants are declared by the author.** A result declared as a constant under another name
   passes the tracer. The list with the stated reasons goes to the reviewers.
5. **Not checked at all:** numbers inside figures (the platform does not regenerate figures),
   integers below 100, years, numbers written in words, digits glued to a name.
   `thesis/` (the long-form markdown of the full profile) is not traced, only the paper.
   The preamble of `main.tex` is read like the text (only lengths are skipped), so a macro or a
   counter defined there cannot carry a number in. Reported as untraced as well: a definition of
   `\rhval` or of its value macros outside `generated/values.tex`, a class or package loaded by
   path, and any local `.sty`, `.cls`, `.def`, `.cfg`, `.clo`, `.ltx`, `.fd` or `.lua` file
   under `paper/` (the tracer does not read them).
   The tracer reads the LaTeX sources, not the typeset PDF: TeX can produce digits that are not
   literals in a source file (a macro that assembles a number, arithmetic, a file pulled in by a
   command the tracer does not know). Sources written to evade the tracer are for the review
   panel, which reads the PDF, to catch.
6. **Runs that are not repeatable fail re-execution.** A metric that depends on wall-clock time,
   an unseeded generator or thread scheduling beyond 1e-6 will be reported as a mismatch if its
   run is drawn, unless the study declares it `nondeterministic: true`. That declaration is the
   author's: the platform refuses it only for the primary metric. A secondary result metric
   declared this way is not confirmed by re-execution; the declaration is public and the
   reviewers are told to fail the number check when a reported finding rests on such a metric.
7. **Metrics files are usually not committed** (`results/raw/` is ignored), so in a cloned
   repository `metrics_sha256` cannot be checked; the hashed log with its metrics line can.
8. **Re-executed code is model-written code.** It runs with the server user's rights in a
   temporary copy; the signal guard and the removal of secrets from the environment are the
   only containment, as for the agent itself.
9. **Legacy rows** carry no hashes. A row whose `schema` field was removed is treated as legacy:
   its hashes are no longer compared. Its metrics are still compared with the `# rh metrics:`
   line when its log has one, and it is still traced and re-executed when drawn.

## The owner's waiver of the run-record check

A run record whose log was overwritten (two runs started together wrote the same log file) fails the record
check for good: the registry is append-only and the author may not edit it. The person who runs the platform can
let such records through for one paper, by name, in `<data dir>/integrity_waivers.json`:

```json
{"lib-2610-00001": {"records": {"2210865633": "<sha256 of that record's line in results/runs.jsonl>", "065ce6facb": "<sha256>"},
                    "approved_by": "mihir-chauhan", "approved_at": "2026-10-10T23:30",
                    "reason": "log file race between two parallel tuning runs"}}
```

- It names run ids, each pinned to the hash of the record's registry line as the owner saw it
  (`rhweb.pipeline.registry_line_hashes`). A waived record that is edited afterwards, or whose id is used for a
  second row, is checked again. A record that is not named still has to check out, and so does everything else:
  numbers traced, sampled runs that reproduce, citations, the build. An entry without `approved_by` and `reason`
  is no waiver.
- Only the platform reads the file, and it is among the paths no agent may read or write (`protected_paths`).
  During a revision the author's `rh check` gets the ids in `RH_WAIVED_RUNS`, so it shows what the platform will
  see; setting that variable by hand changes nothing the platform decides.
- It is not silent. `rh check` lists each waived record as a warning, `results/integrity_report.json` (published
  with the paper) carries `waived_run_problems` and `waiver`, and the reviewers are told which records were not
  checked, with their status, and to treat a result that rests on one as unverified.
- It applies when a revision is carried out (`rhweb revise`). A first submission has no waiver.


## The public snapshot and the one the checks saw

A version's sources are stored twice in the library. `source.orig.tar.gz` is the tree exactly as it was verified:
it is never served, and the reviewers' copies are made from it, so every recorded command, log hash and code hash
holds for what a reviewer runs. `source.tar.gz` is the public copy (rhweb/blind.py): the interpreter's path reads
`python`, the study's folder `.`, the host `worker`, the tools' own files are left out, and the `reviews/` files name
seats only. Where that changed a log, its `log_sha256` in the registry of the public copy is recomputed, so the
registry's log check still passes on what is published; a `code_sha256` may not match a file that was changed for the
same reason. The snapshot says so itself in `BLINDING.md`.
