# Model access: usage credits first, then the fallback keys

Code: `rhweb/agent/fallback.py` (the switch), `rhweb/agent/backends.py` and `rhweb/agent/reviewers.py` (the calls),
`rhweb/executor.py` (holding work, reporting), `rhweb/modelstatus.py` and `admin_templates/_models.html` (the panel).

## The order

| | Tier | Set with | What it can do |
|---|---|---|---|
| 1 | `subscription`: the Claude CLI's own login (the plan's usage credits) | `rhweb agents claude-login` / the Mac's login | everything: studies, revisions, reviews, questions, briefs, the study assistant |
| 2 | `anthropic_api`: a paid Anthropic key, given to the same Claude CLI | `ANTHROPIC_FALLBACK_API_KEY` | everything, exactly as on the subscription |
| 3 | `openai`: a paid OpenAI key, through the chat completions API | `OPENAI_FALLBACK_API_KEY` (or `OPENAI_API_KEY`), model `RH_OPENAI_FALLBACK_MODEL` (default `gpt-5`) | the calls that need no tools: an idea's questions, the brief, the study assistant (which then cannot open the study's files) |

Studies, revisions and Claude review seats need Claude Code's tools and sandbox, so they never run on tier 3:
when neither Claude tier is available they wait in line (the executor gives the job back untouched, no attempt
counted, and asks for no more of that kind until the next check of the subscription). Running them on OpenAI
would need a Codex-driven study runner with the same per-study sandbox; that is a separate piece of work.

## When it switches

- **Away from the subscription:** a call ends with the CLI's own limit message ("You've hit your limit",
  "Claude AI usage limit reached|<time>"), a `rate_limit_event` whose status is `rejected`, or a lost login
  ("OAuth token has expired"). Other failures (a timeout, an overloaded API, a crash) are not the login's fault and
  are not retried elsewhere.
- **Away from a key:** "credit balance is too low", an invalid key, OpenAI's `insufficient_quota`. A refused key is
  tried again after an hour.
- **The call itself is not lost.** A short call is made again at once on the next tier. A study or revision that the
  limit cut off is started again on the key as a resume in the same folder (the agent is told to continue from the
  first unfinished phase); its owner sees no error line for it.
- **Back to the subscription:** while on a key, the subscription is asked once every `RH_MODEL_PROBE_S` seconds
  (default 300; when the CLI reported a reset time further away, just after that reset, but at least every six periods,
  so extra usage bought in between is noticed) with one tiny call (`claude -p` on Haiku, no tools,
  no folder). The moment it answers, new work goes to the subscription again.
- While all is well the executor makes the same tiny call every `RH_MODEL_METER_S` (default 1800) so the dashboard's
  usage meter stays current. `0` turns that off.

The switch is off, and every failure is the plain error it always was, when no fallback key is set and with
`RH_MODEL_AUTH=api` (keys as the primary). Note that `OPENAI_API_KEY` alone counts as a fallback key: it turns the
switch on, and short calls are then made on OpenAI when the subscription is used up.

## The keys stay with the CLI

The fallback key is handed only to the Claude CLI's own process, as its `ANTHROPIC_API_KEY`, and the
subscription's OAuth token is removed from that process. `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` is set with it, so the
shell commands the agent runs (model-written code) do not inherit the key; on Linux that switch also starts Claude
Code's own sandbox, so there it follows `RH_CLAUDE_ENV_SCRUB`, as for the login. **On a Linux executor with a
fallback key, set `RH_CLAUDE_ENV_SCRUB=1`**, or the code an agent or a Claude review seat runs can read the paid key. `rh`, the paper build and re-runs
never get any key. Neither key is written to the state file, the status the executor sends, or a log line.

## What is counted and shown

`<data>/model_fallback.json` on the machine that runs the models (mode 0600): the tier in use and since when, the
last 30 switches with their reason, the subscription's meter (5-hour and weekly use, reset times, as reported in
Claude Code's rate-limit events), and per key: calls, tokens in / out / cache, and dollars. The dollars are Claude
Code's own figure for each call (`total_cost_usd`, list price); a run stopped before its last line is estimated from
its messages' tokens at list price (Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku $1/$5 per million; OpenAI
`RH_OPENAI_PRICE_IN`/`_OUT`, default $1.25/$10) and the estimated part is shown separately.

The executor sends a snapshot to the site (`POST /internal/executor/model-status`, the executor token as for every
address) when something changed and at least every five minutes. The site keeps the last one per executor in
`<data>/model_status.json` (plain values only, bounded) and admin.stemma.pub shows it on the Overview page under
**Model access**. A panel that has not been refreshed for 15 minutes says so.
