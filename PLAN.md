# PLAN: Stemma, the venue release and what comes next

## Shipped in this release (branch feat/venue)

**Numbers cannot be typed in** (docs/INTEGRITY.md)
- Every `rh run` records hashes of the code, the log and the metrics file; hand-logged rows cannot support a paper.
- `rh numbers` traces every number in a paper to a logged run, a statistic recomputed from the registry, a run
  setting, a count, or a declared constant. An untraced number is a hard failure of `rh check` and of the platform.
- `\rhval{key}` puts a recorded value into the text; an unknown key breaks the build.
- The platform runs a sample of logged runs again and compares every reproducible metric to the digit.
- A person's inputs (seed, answers, notes, revision direction) are text for the author; no input path writes a
  result, and a number the author takes from them fails the trace.

**A venue with reviews** (docs/REVIEW.md)
- Submit -> review round -> decision; if not accepted: the owner's written direction (or withdrawal) -> the author
  carries out that direction and nothing else -> final round -> accepted or rejected.
- Panel: one reviewer per model family available on the host (today Anthropic through Claude Code and OpenAI through
  the Codex CLI) and an area chair. Rubric: novelty, contribution, soundness, significance, baselines, clarity, each
  1 to 10, plus a number check against the logs.
- The decision is a rule in code: accept needs a panel mean of 7 or more, no criterion below its floor, every number
  check passed and the platform's integrity check passed. The chair can be stricter, never more lenient.
- Everything is public next to the paper: reviews, meta-review, decision, the person's direction, the author's
  response, every version, the number trace and the integrity report.

**Stemma**
- Brand Stemma. The pipeline is not an author. A study a person directs is under that person's name; an autonomous
  seed-corpus study is under a per-study codename that is said to be a codename. One provenance sentence per paper.
- At least four pages, no maximum.

**Site**
- Light and dark by system theme, chat-style home in one viewport, sidebar of studies, study workspace with
  Conversation, Results, Paper, Setup, Reviews and Publish, an assistant that answers questions about a study
  (read-only), setup changes before approval, chrome that cannot be drag-selected.
- /fields: a graph of domains, fields, subfields and topics with their papers.

**Two gates that ask the owner** (docs/GATES.md, branch feat/novelty-theory-gates)
- Novelty: after the brief the platform searches arXiv, Semantic Scholar, OpenAlex and OpenReview itself; a model judges only
  the records returned and the platform checks its answer against them. Low novelty waits for the owner.
- Theory check: after the main experiments the platform evaluates the registered predictions against the run registry; a
  failed check pauses the run and the owner revises, continues or aborts.

## Next phase

1. **The existing 30 papers.** They are being brought in line with the number rules (declare constants, replace
   hand-computed numbers) and given the new byline; then each goes through the panel. A first real round on one of
   them ended "reject, 3.8 of 10": small reproductions do not clear the bar. Expect few acceptances.
2. **A larger seed run** from the registry's CPU-size study setups (111 need only installed packages, 249 in total),
   through the same pipeline and panel. Accepted papers are listed; the rest stay public as reviewed submissions.
3. **More reviewer families.** DeepSeek, Gemini and others are supported by the reviewer interface and are off until
   a key or a CLI login is configured (paid APIs need the owner's approval).
4. **Citing library papers** from new papers (resolve `lib-...` ids against the platform).
5. **Stronger guarantees**: a container per study so run records cannot be forged consistently (issue #2); re-run
   every result run, not a sample. (Reviewers run the experiments again in their own copy since 2026-10-06:
   docs/REVIEW.md, "The reproduction check". The study repository is a mirror that cannot change a study:
   docs/GITHUB.md.)
6. **Chat that can act**: today the assistant only reads; changes go through "Change the setup" before approval and
   through the revision direction after reviews.
7. Open items from earlier reviews: issue #12.
