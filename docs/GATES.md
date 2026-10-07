# The two gates: novelty and theory

A study stops and asks its owner at two points. Both are rules in code (`rhweb/gates.py`). At the
theory check a model supplies words only. At the novelty gate a model also supplies the level
(low, moderate, high) the rule acts on; everything it says about a paper is checked against the
search records, and it never supplies a number.

| Gate | When | Stops when | The owner chooses |
|---|---|---|---|
| Novelty | after the brief, before approval; nothing held, nothing run | the search finds the idea already done, or the search could not be done | revise the idea, search again, continue anyway, drop |
| Theory check | inside the run, after the main experiments | the logged runs contradict a registered prediction, or support none | revise with a direction, continue, abort |

Switches: `RH_NOVELTY_GATE=0`, `RH_THEORY_GATE=0`. Both are on by default.

## How much the owner is asked: the autonomy setting

Each account chooses a level on `/settings` (`users.autonomy`; `gates.AUTONOMY`). It is read every time
a study of that account reaches a gate, so a change applies to studies already under way from their
next gate. Changing it never answers a gate that is already waiting.

| Level | Questions and brief | Novelty gate | Theory check |
|---|---|---|---|
| Hands-on | asked, approved by the owner | always waits: also when nothing close was found (`hold`), the owner confirms or revises | always waits: also when the predictions hold (`hold`), the owner continues, revises or stops |
| Balanced (default) | asked, approved by the owner | waits on low novelty or an undone search | waits when a prediction is contradicted or none is supported |
| Autopilot | questions skipped (the brief is written from the seed); the brief is approved and the credits held automatically | never waits: a stopped gate (low novelty, or a search that could not be done) is continued and recorded as continued automatically | never waits: the study is finished as the result it is, recorded the same way; no sample of runs is executed again and no account is asked of the model, since nobody is about to read them (the final checks still re-execute a sample) |

What Autopilot does not change: the searches and the check still run and their reports are still
written into the study (`literature/novelty_gate.md`, `results/THEORY_CHECK.md`), each marked
"continued automatically ... nobody was asked"; the author agent is still told that the predictions
did not hold and writes the paper as that result. The study page lists what was decided without
asking ("Decided for you on Autopilot") when the study ends. Autopilot stops for hard reasons only:
an error, the final checks failing, not enough credits, the account already having as many studies
at work as it may, or the account no longer being allowed to start compute (`Runner._auto_start`,
`autopilot_may_start`; the study then waits for a click on Approve, with the reason in its log).
On a server with a model backend and no allow-list, where the right to start compute belongs to the
owner's signed-in session, nothing is approved automatically. Submitting a paper for review is
never automatic.

Hands-on details: the hold is decided in the same write that makes the search's outcome visible, and
`/start` checks it again (`Runner.confirm_first`), so an unconfirmed report cannot be started past.
A direction given at a check that held is passed to the author as such: the author is not told the
predictions failed. If the theory check itself could not be computed there is nothing to confirm and
the study does not wait there.

What the author is told about the check is rebuilt from the stored round at every session
(`pipeline.author_gate`), so a session that is resumed after a restart, or run again after a
failure, gets the same instruction.

Code: `Runner.autonomy`, `_clarify`, `_settle_novelty`, `_auto_start`, the theory block of `_run`;
`gates.autopilot_summary`; `GET/POST /settings`.

## 1. The novelty gate

State `surveying`, then `awaiting_novelty` or `awaiting_approval` (`Runner._after_brief`, `_survey`,
`resolve_novelty`; `POST /api/projects/{id}/novelty`).

1. **Queries.** The backend proposes 5 or 6 search queries from the brief (`prompts/novelty_queries.md`).
   If it returns none, the platform builds them from the brief's own words.
2. **Search.** The platform, not the agent, runs every query against arXiv, Semantic Scholar, OpenAlex
   and OpenReview (`rh/lit.py`, paced by `rh/netpace.py`). An index that fails is recorded by name.
   Hits are merged by arXiv id, DOI and title; the 40 records closest to the brief are kept.
3. **Judgement.** The model gets those records (id, title, abstract) and nothing else: no tools, no
   web. It returns `low | moderate | high`, the closest papers, what each did, a result quoted from
   its abstract, the overlap, what is left open, ways to change the idea, and up to three follow-up
   queries (searched once, then judged again).
4. **Validation** (`validate_assessment`). Before anything is stored:
   - a paper it names must be one of the records; anything else is dropped and counted;
   - title, authors, year, venue and link are taken from the record, never from the model's text;
     the link is built from the record's arXiv id or DOI when it has one;
   - a "reported result" must stand in that paper's abstract word for word; what is shown is the
     whole sentence of the abstract around it (a clause cut from a sentence can reverse it);
     otherwise it is dropped;
   - a quantity in the model's summary of a paper must be in that paper's abstract or the brief,
     else the summary is replaced by the abstract's first sentence (and labelled as such). A
     quantity is any token with a digit (`.93`, `x47` and `2.5x` included; a token that is not a
     plain number passes only if the abstract writes it; `93` is not a number of an abstract that
     says `93.1`) and a quantity in words: the cardinals up to ninety, "hundreds", "a dozen",
     "percent", "twice", "three times", "five-fold", "a third", "a factor of", "an order of
     magnitude", "majority";
   - text that names something the records do not is dropped. Papers are named by record id only,
     and the id is replaced by the record's author and year after the check. A venue, an arXiv id,
     a DOI or a year in brackets always counts as naming. "Surname et al." passes only where the
     records or the brief write that same "Surname et al."; a name with a year, a quoted or
     capitalised title, and any capitalised word inside a sentence must be words of the records
     or the brief (so a surname, a method or a system they do not mention is caught). The first
     word of a sentence passes when it is an ordinary word or shares its stem with a word of the
     records;
   - web addresses in model text are removed.
5. **Rule.** The study stops when the judgement is `low`, when any paper is judged to do the same
   thing, or when the search is not a search: fewer than two indexes answered, no papers, or no
   judgement (`unverified`). Otherwise it goes on to approval with the report above the brief.

What the page says and does not say: results are "as the authors report them, quoted from the
abstract"; titles and abstracts were read, not full texts; a pass reads "no paper that already does
this was found among the ones read", never "novel".

The owner's choices at the gate:

| Choice | What happens |
|---|---|
| Revise the idea | the note joins the brief's notes with the closest papers named; the brief is rewritten; the literature is searched again. A rewritten brief with the same question, method and hypotheses is not searched again: the study stays at the gate and says so |
| Search again | the same brief, a new search (for an index that was down) |
| Continue anyway | recorded with the owner's login and time; the study goes to approval |
| Drop | the study is cancelled; "run again" is refused for it |

A study gets 6 searches. When they are used up and the brief changes to another idea, the study
waits at the gate marked as not searched for that idea: an earlier pass or override is never
carried over to a different idea. Starting a study whose brief is not the one last searched for
(a search that broke down) runs the search first. Revising and searching again count against the account's daily model
quota. The report (and an override) is written to `literature/novelty_gate.md` and `.json` in the
study repository; the author agent is told to read it, cite the closest papers through `rh lit cite`
and say in the paper what they already showed. Before a workspace exists the assistant reads the
same report from `data/prestudy/<id>/`, so the owner can ask about the papers at the gate.

## 2. The theory check

State `awaiting_theory` (`Runner._run`, `_theory_checkpoint`, `resolve_theory`;
`POST /api/projects/{id}/theory`).

1. **Registered predictions.** In its first phase the author writes each hypothesis a comparison can
   decide into `research.yaml`:
   `{id: H1, statement: "...", test: {metric, task, system, versus, expect: higher|lower}}`.
   When that phase is marked done the platform stores its own copy (`snapshot_predictions`) with the
   number of main-group runs that existed. That copy is what is evaluated, also when it holds no
   checkable prediction: a prediction that appears in `research.yaml` only later is reported as a
   change, not evaluated. If the platform has no copy at all, the page says so.
2. **Two sessions.** The run is told to stop after phase 4 (experiments). The platform then
   evaluates the stored predictions; if they hold, a second session continues with the ablations,
   results and paper.
3. **Evaluation** (`theory_check`). Only registry rows that `rh run` produced and whose records agree
   with their logs (`registry.verify_rows`) are used; hand-logged and inconsistent rows are listed as
   left out. Per prediction and task: mean, standard deviation and n of both systems, the
   difference, and a paired t-test over seeds (Welch when the seeds differ). `supported`: the
   predicted direction with p < 0.05. `contradicted`: the opposite direction with p < 0.05.
   `inconclusive`: anything between. No variation across seeds and a non-zero difference counts as
   decided. With no checkable prediction, the method is compared with its best baseline on the
   primary metric per task.
4. **Rule.** The run pauses when a prediction is contradicted or none is supported. A check that
   cannot test anything (no runs) does not pause: the final checks deal with that.
5. **Before asking.** The platform runs a sample of the logged runs again (`reexecute_runs`) and
   reports whether the values matched. The model is asked for an account and alternatives
   (`prompts/theory_explain.md`); it is kept only if every quantity in it (digits or words, as above) is in the measured table
   at the precision written, with no conversion (a share is not a percentage), and if it names
   nothing the report and the brief do not name (`numbers_supported`, `names_other_work`); else the
   platform's own sentences are shown.

The owner's choices:

| Choice | What happens |
|---|---|
| Revise | a direction of 20 to 4000 characters, in the owner's words; the author carries it out (`rh reopen setup`), keeps every earlier run, and stops again after the experiments; the check runs again and says the new predictions were written after the earlier results. At most 3 directions |
| Continue | the study is finished as the negative or mixed result it is |
| Abort | the study is cancelled; nothing more is charged |

Billing: the pause settles the compute used so far (no agent fee). Revising or continuing holds the
estimate again; without the credits the answer is refused (402) and the study keeps waiting.

Every round and decision is written to `results/THEORY_CHECK.md` and `theory_check.json` in the
study repository.

## Where the enforcement stops

- The checks on model text are word-level checks, not understanding. Still possible: a name written
  without a capital; a name as the first word of a sentence when it is also an ordinary word or
  shares a stem with a word of the records; a "Surname et al." that one record's abstract cites,
  attached to another paper; a paper alluded to without being named; a quantity in a wording the
  list does not have ("nearly all"); and a wrong statement made only of the records' own words and
  numbers. The page labels the model's paragraph as its reading and shows each abstract's own
  sentence beside it.
- The checks reject more than they must: a summary that mentions a method the abstract does not
  name is replaced by the abstract's first sentence. That is the intended direction of error.
- The overall reasoning, the gap and the suggested changes are checked against the numbers of all
  the records read together, so a figure from one abstract could be attached to another paper
  there. The per-paper fields are checked against that paper alone.
- A theory check that cannot be computed at all (an unreadable registry) does not pause the run:
  the final checks refuse such a study anyway. The novelty gate fails the other way: a search that
  could not be done stops the study.

- The novelty judgement reads abstracts. A quoted sentence is really the authors'; whether the model
  read the paper's contribution correctly is not checked, which is why the abstract's own words are
  shown next to the model's.
- Four indexes are not the literature. A pass is absence of evidence among the records read.
- The predictions are the author agent's own. The platform's copy prevents rewriting them after the
  runs; it cannot tell a prediction registered in good faith from one written to be safe.
- An agent that ignores the instruction to stop after the experiments is still checked on what it
  logged, but will have spent compute on work the owner may discard.
- With three seeds a t-test has little power: a real effect is often `inconclusive`. That pauses the
  study only when no prediction at all is supported.
