"""Reviewer backends: the panel members and the area chair of a review round (rhweb/review.py).

Every backend answers two calls and states who it is (`family`, `model`, `label`):

  review(materials, *, round, previous, rubric_prompt)        -> the reviewer's raw JSON object
  meta_review(materials, reviews, rule_preview, *, previous)  -> {"recommendation", "meta_review", ...}

`claude` (Anthropic) and `codex` (OpenAI) are headless coding agents: they run in the read-only copy
of the submission and read the paper, the tables and the run registry themselves, and for the
reproduction check each gets a writable copy of its own in which it runs the study's code again
(`rerun_copy`). A family reached through an OpenAI-style chat API has no tools: it is given the
paper's text and tables in the prompt, cannot run code, and its label says so. `MockReviewer` uses
no model.

The raw reply is validated by `review.normalize_review`; which family and model wrote a review is
recorded from the backend that ran, never from what the reply claims.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .. import review as rv
from ..review import Materials, ReviewError
from .backends import AgentError, _claude_env, _prompt_args, claude_reply, guarded, prompt_on_stdin, signal_guard, stop_group, stop_tree
from . import fallback, jail

DEFAULT_PANEL = "anthropic:opus,openai:codex"       # one seat per model family
DEFAULT_CHAIR = "anthropic:opus"
DEFAULT_TIMEOUT_S = 0                  # no time limit on a review (RH_REVIEW_TIMEOUT sets one, in seconds, where wanted)
RERUN_SHARE = 0.4                       # of a time limit, where one is set: what a reviewer is told it may spend on reruns

# Families reached through an OpenAI-style chat completions API: base URL, and the environment variable holding the key.
# Another family can be added without code: RH_REVIEW_<FAMILY>_BASE_URL and RH_REVIEW_<FAMILY>_KEY_ENV.
API_FAMILIES = {
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "google": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
}

AGENT_ACCESS = """## Where the submission is

The current directory is a read-only copy of the submission: `paper/main.pdf`, `paper/sections/*.tex`,
`BRIEF.md`, `results/runs.jsonl`, `results/tables/`, `results/logs/`, `method/`, and, when the study has
them, `paper/number_trace.json` and `results/integrity_report.json`. Read what you need with your tools.
Nothing can be written here. When you have finished, reply with the JSON object described above and
nothing else."""

RERUN_ACCESS = """## Where to run the code again (the reproduction check)

A writable copy of the submission, made for you alone, is at `{rerun}`. Run the recorded commands
there, from the working directory each run records, and nowhere else; the current directory stays as
it is. The interpreter the study's experiments ran with is `{python}`: use it wherever a recorded
command says `python`. Give each run the environment its registry row records: `RH_PROJECT` is the
writable copy, `RH_SEED` the run's seed, `RH_METRICS_FILE` the row's `provenance.metrics_file` (inside
the copy; delete the old file first, so that you read what your run wrote), and the variables in
`provenance.env`. Use `{tmp}` for temporary files. Do not use the network. {inputs}
{budget} `provenance.duration_s` says how long each run
took. The copy is deleted when you have answered."""
INPUTS_COPIED = ("The study's input data that is not part of the repository (`data/`) was copied into the writable copy "
                 "from the study's workspace.")
INPUTS_MISSING = ("The copy holds the files of the study's repository. Input data the study kept outside the repository "
                  "(`data/`, which is not tracked) is not in it: a run that cannot start only because such a file is missing "
                  "is not a mismatch. Name it in `notes` as a run you could not execute, and do not count it.")
MAX_INPUT_BYTES = 2 * 1024 ** 3         # input data copied for one reviewer's reruns

INLINE_ACCESS = """## The submission

You have no file access. The brief, the paper's sections, the result tables, the number trace, the
integrity report and the head of the run registry follow; where a file was cut, a note says so. You
cannot open the run logs or the code, and you cannot run anything: report the reproduction check as
"not_run". Check the numbers against what you were given, count only the numbers you actually
compared, and in the weaknesses name what you could not check. Lower your confidence accordingly.

{materials}

Reply with the JSON object described above and nothing else."""

# ---- processes this module started and has not seen end (so a stopping server can stop them: `stop_running`)
_running: set[int] = set()
_running_lock = threading.Lock()


def stop_running() -> int:
    """Stop every reviewer process this module started that is still running. Returns how many."""
    with _running_lock:
        pids = list(_running)
    for pid in pids:
        stop_tree(pid)
    return len(pids)


def reviewer_env(extra: dict | None = None, seat_key: str | None = None, auth: str | None = None) -> dict:
    """Environment of a reviewer process: as for the author agent (subscription login, no repository
    tokens, no platform secrets), and without any provider API key: a reviewer runs shell commands.
    `auth=fallback.ANTHROPIC`: the Claude seat on the fallback key (rhweb/agent/fallback.py), which `_claude_env` gives
    the CLI alone (its shell commands do not inherit it)."""
    env = _claude_env(extra, model=True, auth=auth)
    fallback_key = env.get("ANTHROPIC_API_KEY") if auth == fallback.ANTHROPIC else None
    paid = {seat_key} if seat_key and backends_model_auth() == "api" else set()     # RH_MODEL_AUTH=api: the seat's own key stays, no other
    for k in [k for k in env if k.endswith("_API_KEY") and k not in paid]:
        env.pop(k, None)
    for k in paid:
        if os.environ.get(k):
            env[k] = os.environ[k]
    if fallback_key:
        env["ANTHROPIC_API_KEY"] = fallback_key
    return env


def backends_model_auth() -> str:
    from .backends import model_auth
    return model_auth()


def run_cli(cmd: list[str], *, cwd: Path, timeout_s: int, stdin: str | None = None, what: str = "the reviewer",
            env: dict | None = None, seat_key: str | None = None, auth: str | None = None) -> tuple[int, str, str, float]:
    """Run a reviewer process in its own session. `timeout_s` 0 (the default setting): no time limit; above 0, on the
    limit the whole process tree is stopped. Whatever it left running is stopped when it ends. -> (exit code, stdout,
    stderr, seconds)."""
    started = time.time()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=reviewer_env(env, seat_key, auth), stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    except OSError as e:
        raise ReviewError(f"{what} could not be started: {e}") from e
    with _running_lock:
        _running.add(proc.pid)
    try:
        try:
            out, err = proc.communicate(stdin, timeout=timeout_s if timeout_s and timeout_s > 0 else None)
        except subprocess.TimeoutExpired:
            stop_tree(proc.pid)
            proc.communicate()
            raise ReviewError(f"{what} exceeded its time limit of {timeout_s // 60} minutes and was stopped") from None
    finally:
        with _running_lock:
            _running.discard(proc.pid)
        stop_group(proc.pid)            # background jobs the reviewer left behind
    return proc.returncode, out or "", err or "", time.time() - started


def _read_plain_file(path: Path, limit: int = 4_000_000) -> str:
    """A reply file a reviewer process wrote, read as a plain file and never through a link: in the container the
    directory is the reviewer's own, and a link there could point at anything the platform can read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as f:
        import stat
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return ""
        return f.read(limit).decode("utf-8", "replace")


def _on_path(binary: str, env: dict | None = None) -> bool:
    return shutil.which(binary, path=(env or os.environ).get("PATH")) is not None


def experiment_python() -> str:
    """The interpreter studies run their experiments with (RH_PYTHON) when it is configured and exists, else this one."""
    exe = os.environ.get("RH_PYTHON") or ""
    return exe if exe and Path(exe).exists() else sys.executable


def _copy_inputs(src: Path, dest: Path) -> bool:
    """The study's untracked input data into a rerun copy: regular files only, nothing through a link, and nothing at
    all when it is larger than MAX_INPUT_BYTES. Returns whether it was copied."""
    src = Path(src)
    if not src.is_dir() or src.is_symlink():
        return False
    files, total = [], 0
    for dirpath, dirs, names in os.walk(src):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(dirpath, d)))
        for n in sorted(names):
            p = Path(dirpath) / n
            if p.is_symlink() or not p.is_file():
                continue
            total += p.stat().st_size
            if total > MAX_INPUT_BYTES:
                return False
            files.append(p)
    for p in files:
        out = dest / p.relative_to(src)
        if out.exists():                    # a tracked file of the same name: the submitted one stays
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, out)
    return bool(files)


@contextmanager
def rerun_copy(materials: Materials):
    """A writable place for one reviewer's reproduction check, removed afterwards: `<scratch>/submission`, a copy of
    the review copy (plus the study's untracked input data, when the platform knows where it is: `materials.inputs`),
    and `<scratch>/tmp` for temporary files. It lives outside the review copy and the study. Yields the copy; the
    scratch directory is `copy.parent`."""
    scratch = Path(os.path.realpath(tempfile.mkdtemp(prefix="rh-rerun-")))
    try:
        copy = scratch / "submission"
        try:
            shutil.copytree(materials.root, copy, symlinks=True)
            rv._set_mode(copy, writable=True)
            for p in copy.rglob("*"):       # the snapshot keeps no mode bits: a script a recorded command starts must be startable
                if p.is_file() and not p.is_symlink():
                    with p.open("rb") as f:
                        if f.read(2) == b"#!":
                            os.chmod(p, 0o755)
            (scratch / "tmp").mkdir()
            inputs = getattr(materials, "inputs", None)
            if inputs and _copy_inputs(Path(inputs), copy / "data"):
                (scratch / "inputs_copied").write_text("1\n")       # what `rerun_access` tells the reviewer
        except (OSError, shutil.Error) as e:
            raise ReviewError(f"the copy for the reproduction check could not be made: {str(e)[:200]}") from e
        yield copy
    finally:
        if scratch.is_dir():
            rv._set_mode(scratch, writable=True)       # a rerun may have left read-only files behind
        shutil.rmtree(scratch, ignore_errors=True)


def rerun_access(copy: Path, timeout_s: int) -> str:
    scratch = Path(copy).parent
    return RERUN_ACCESS.format(rerun=copy, python=experiment_python(), tmp=scratch / "tmp",
                               inputs=INPUTS_COPIED if (scratch / "inputs_copied").exists() else INPUTS_MISSING,
                               budget=(f"You have about {max(5, int(timeout_s * RERUN_SHARE // 60))} minutes for reruns in total;" if timeout_s and timeout_s > 0
                                       else "There is no time limit on reruns: rerun what the check needs, no more;"))


class _Base:
    family = ""
    model = ""
    label = ""
    access = ""
    runs_code = False       # whether this reviewer can run the study's code again (the reproduction check)

    def identity(self) -> dict:
        return rv.reviewer_identity(self)

    def _stamp(self, raw: dict, model: str | None, seconds: float) -> dict:
        # set after parsing, so nothing in the model's reply can stand in for it
        raw["_backend"] = {"model": model or self.model, "duration_s": seconds, "access": self.access, "runs_code": self.runs_code}
        return raw


# =============================================================================== anthropic
class ClaudeReviewer(_Base):
    """Headless Claude Code in the review copy. `--safe-mode` keeps this machine's personal settings
    out; permission prompts are auto-denied, so the allow-list is the whole tool set: Read, Glob, Grep and Bash
    (behind the signal guard); the Write, Edit, web and sub-agent tools are off. Bash itself is not confined to
    the review copy (research-harness issue #2): the copy is read-only on disk and thrown away afterwards."""
    family = "anthropic"
    TOOLS = "Read,Glob,Grep,Bash"
    DENIED = "Write,Edit,NotebookEdit,Agent,WebFetch,WebSearch"
    access = "agent with file access: reads the paper, tables, run registry and logs; can run the code again in a copy of its own"
    runs_code = True

    def __init__(self, model: str = "opus", bin_path: str = "claude", timeout_s: int = DEFAULT_TIMEOUT_S):
        self.model, self.bin, self.timeout_s = model, bin_path, timeout_s
        self.label = f"Claude {model} (Anthropic, via Claude Code)"

    def available(self, env: dict | None = None) -> bool:
        return _on_path(self.bin, env)

    def command(self, prompt: str, own=None, *, read=None) -> list[str]:
        """The reviewer process, always behind the guard (see `guarded`). `own`: the directory of its reproduction
        check, the one place it may write (in the container it becomes its user's); `read`: the review copy. With
        them the macOS sandbox refuses every other study's workspace, copy and scratch folder."""
        return guarded([self.bin, *_prompt_args(prompt), "--model", self.model, "--output-format", "json", "--safe-mode",
                        "--permission-prompts", "none", "--allowedTools", self.TOOLS, "--disallowedTools", self.DENIED,
                        "--no-session-persistence"], own, read=read)

    def _ask(self, prompt: str, cwd: Path, rerun: Path | None = None) -> tuple[str, str | None, float]:
        try:
            cmd = self.command(prompt, [rerun] if rerun else [], read=[cwd])
        except AgentError as e:
            raise ReviewError(str(e)) from e
        # this seat's reply is the process's own output, so nothing a rerun leaves behind can stand in for it.
        # On the subscription first; when its usage limit refuses the seat, again at once on the fallback key
        # (rhweb/agent/fallback.py). With no Claude login left, ModelUnavailable: the review waits for one.
        sw, spent = fallback.SWITCH, 0.0
        for _ in range(len(fallback.CLAUDE_TIERS) + 1):
            auth, started = sw.claude_mode(), time.time()
            rc, out, err, seconds = run_cli(cmd, cwd=cwd, timeout_s=self.timeout_s, what="the reviewer",
                                            stdin=prompt if prompt_on_stdin() else None, seat_key="ANTHROPIC_API_KEY", auth=auth)
            spent += seconds
            try:
                reply = claude_reply(rc, out, err, auth, "claude", self.model)
            except fallback.LimitHit as hit:
                sw.limit_hit(auth, hit.kind, hit.detail, hit.resets_at)
                continue
            except AgentError as e:
                raise ReviewError(str(e)) from None
            if reply.get("is_error"):
                raise ReviewError(str(reply.get("result"))[:300])
            sw.ok(auth, started)
            return str(reply.get("result") or ""), _claude_model(reply), spent
        raise ReviewError("the Claude seat could not be filled: no Claude login is available right now")

    def review(self, materials: Materials, *, round: int, previous: dict | None, rubric_prompt: str) -> dict:
        with rerun_copy(materials) as copy:
            text, model, seconds = self._ask(rubric_prompt + "\n\n" + AGENT_ACCESS + "\n\n" + rerun_access(copy, self.timeout_s),
                                             Path(materials.root), rerun=copy.parent)
        return self._stamp(rv.parse_json_reply(text), model, seconds)

    def meta_review(self, materials: Materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> dict:
        prompt = rv.build_meta_prompt(materials, reviews, rule_preview, previous=previous) + "\n\n" + AGENT_ACCESS
        text, model, seconds = self._ask(prompt, Path(materials.root))
        return self._stamp(rv.parse_json_reply(text, require=("recommendation",)), model, seconds)


def _claude_model(reply: dict) -> str | None:
    """The model id that did the work, from Claude Code's usage report (the one with the most output)."""
    usage = reply.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None
    return max(usage, key=lambda m: (usage[m] or {}).get("outputTokens", 0) if isinstance(usage[m], dict) else 0)


# =============================================================================== openai
def codex_guard(cmd: list[str], own=()) -> list[str]:
    """`codex exec --sandbox read-only` runs every command the model writes inside codex's own kernel
    sandbox: no writes anywhere, and signals only to its own processes (tried on this machine,
    2026-10-02: `kill <pid of an outside process>` fails with "operation not permitted"; `touch` in the
    working directory fails). `--sandbox workspace-write` (a reviewer's reproduction check) differs in one
    thing: writes are allowed in the working directory and the directory added with `--add-dir` (the
    temporary directories are excluded by `CodexReviewer.command`); signals and the network are as closed
    (tried 2026-10-05). macOS does not allow a
    sandbox inside a sandbox, so behind the platform's
    signal guard those commands all fail (`sandbox_apply: Operation not permitted`). Where the platform
    has a signal guard, codex's sandbox is therefore the guard; elsewhere the host's policy applies
    (`guarded`: refused unless the operator opted in)."""
    if jail.is_prefix(signal_guard()):      # the container: codex and what it starts run as a user of their own, with a copy of the login
        return guarded(cmd, own, codex_auth=True)
    return cmd if signal_guard() else guarded(cmd)


class CodexReviewer(_Base):
    """The OpenAI family through the `codex` CLI (non-interactive `codex exec`, the machine's ChatGPT
    login). Working directory = the review copy, no user configuration or rules, no session kept; the
    reply is constrained to the review's JSON schema. The chair runs in codex's read-only sandbox. A
    reviewer runs in its workspace-write sandbox with one extra writable directory, its own scratch
    directory for the reproduction check, and with the machine's temporary directories taken out of the
    writable set: tried on this machine (2026-10-05, codex 0.157.1, `codex sandbox` with the same
    settings), in that sandbox a write to $TMPDIR, to /tmp and to the home directory fails, a write to the
    added directory succeeds, a signal to a process outside it fails ("operation not permitted"), and there
    is no network. The working directory is the review copy, read-only on disk, its digest checked after
    the round. The reply file the platform reads is in a directory the sandbox cannot write."""
    family = "openai"
    access = "agent with file access: reads the paper, tables, run registry and logs; can run the code again in a copy of its own"
    runs_code = True

    def __init__(self, model: str | None = None, bin_path: str = "codex", timeout_s: int = DEFAULT_TIMEOUT_S, effort: str = "high"):
        self.model_arg, self.bin, self.timeout_s, self.effort = model, bin_path, timeout_s, effort
        self.model = model or "codex default model"
        self.label = f"OpenAI {model} (via Codex CLI)" if model else "OpenAI (via Codex CLI, its default model)"

    def available(self, env: dict | None = None) -> bool:
        return _on_path(self.bin, env)

    def command(self, root: Path, last_message: Path, schema: Path | None = None, rerun: Path | None = None) -> list[str]:
        """`rerun`: the reviewer's writable place for the reproduction check (the scratch directory that holds its copy
        of the submission and its temporary files). Only with it is the sandbox workspace-write, and then that directory
        is the one place added to it: the machine's temporary directories are taken out of the sandbox's writable set,
        because the platform keeps its own files there (this reviewer's reply, the other reviewers' copies)."""
        if jail.enabled() and os.environ.get("RH_CODEX_SANDBOX", "").strip().lower() == "jail":
            # a host whose kernel refuses codex its own sandbox: the reviewer's user (the jail) is then the whole boundary
            sandbox_off = True
        else:
            sandbox_off = False
        sandbox = ["--sandbox", "danger-full-access"] if sandbox_off else ["--sandbox", "read-only"] if rerun is None else [
            "--sandbox", "workspace-write", "--add-dir", str(rerun),
            "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true", "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
            "-c", "sandbox_workspace_write.network_access=false"]
        cmd = [self.bin, "exec", *sandbox, "-C", str(root), "--skip-git-repo-check", "--ephemeral",
               "--ignore-user-config", "--ignore-rules", "--color", "never", "-c", f'model_reasoning_effort="{self.effort}"',
               "-o", str(last_message)]
        if schema is not None:
            cmd += ["--output-schema", str(schema)]
        if self.model_arg:
            cmd += ["-m", self.model_arg]
        try:
            return codex_guard(cmd + ["-"], [p for p in (last_message.parent, rerun) if p])     # the prompt is read from stdin
        except AgentError as e:
            raise ReviewError(str(e)) from e

    def _ask(self, prompt: str, cwd: Path, schema: dict | None, rerun: Path | None = None) -> tuple[str, str | None, float]:
        with tempfile.TemporaryDirectory(prefix="rh-review-") as tmp:      # outside the review copy
            last = Path(tmp) / "last_message.txt"
            schema_file = None
            if schema is not None:
                schema_file = Path(tmp) / "schema.json"
                schema_file.write_text(json.dumps(schema))
            # with a rerun directory, temporary files of whatever the model runs go there, not where `last` lives
            rc, out, err, seconds = run_cli(self.command(cwd, last, schema_file, rerun), cwd=cwd, timeout_s=self.timeout_s,
                                            stdin=prompt, what="the reviewer", env={"TMPDIR": str(rerun / "tmp")} if rerun else None,
                                            seat_key="CODEX_API_KEY")
            text = _read_plain_file(last)
        if rc != 0:
            raise ReviewError(f"codex exited {rc}: {(err or out).strip()[-300:]}")
        m = re.search(r"^model:\s*(\S+)", err, re.MULTILINE)       # the header codex prints: the model it actually used
        return text.strip() or out, (m.group(1) if m else None), seconds

    def review(self, materials: Materials, *, round: int, previous: dict | None, rubric_prompt: str) -> dict:
        with rerun_copy(materials) as copy:
            text, model, seconds = self._ask(rubric_prompt + "\n\n" + AGENT_ACCESS + "\n\n" + rerun_access(copy, self.timeout_s),
                                             Path(materials.root), rv.review_schema(), rerun=copy.parent)
        return self._stamp(rv.parse_json_reply(text), model, seconds)

    def meta_review(self, materials: Materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> dict:
        prompt = rv.build_meta_prompt(materials, reviews, rule_preview, previous=previous) + "\n\n" + AGENT_ACCESS
        text, model, seconds = self._ask(prompt, Path(materials.root), rv.meta_schema(bool(rule_preview.get("final_round"))))
        return self._stamp(rv.parse_json_reply(text, require=("recommendation",)), model, seconds)


# =============================================================================== OpenAI-style chat APIs
class OpenAICompatibleReviewer(_Base):
    """A family reached through an OpenAI-style chat completions API (DeepSeek and others). It has no
    tools, so the submission is put into the prompt (`review.inline_materials`). The API key is read
    from `api_key_env` when a call is made and is never stored or logged."""
    access = "text only: the paper's sections, tables, number trace and integrity report in the prompt; no access to logs or code"

    def __init__(self, family: str, base_url: str, api_key_env: str, model: str, timeout_s: int = 900, post=None,
                 max_chars: int = 120_000):
        self.family, self.base_url, self.api_key_env, self.model = family, base_url.rstrip("/"), api_key_env, model
        self.timeout_s, self.max_chars, self._post = timeout_s, max_chars, post
        self.label = f"{model} ({family}, API; paper text and tables only, no file access)"

    def available(self, env: dict | None = None) -> bool:
        return bool((env or os.environ).get(self.api_key_env))

    def _chat(self, prompt: str) -> tuple[str, str | None, float]:
        key = os.environ.get(self.api_key_env)
        if not key:
            raise ReviewError(f"{self.api_key_env} is not set")
        post = self._post
        if post is None:
            import requests
            post = requests.post
        body = {"model": self.model, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": "You are a reviewer for a selective research venue. You answer with one JSON object."},
                             {"role": "user", "content": prompt}]}
        started = time.time()
        for attempt in (1, 2):
            failure = None
            try:
                r = post(f"{self.base_url}/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=dict(body),
                         timeout=self.timeout_s)
            except Exception as e:      # a transport error can carry the request, key included: keep its type only,
                failure = type(e).__name__
            if failure:                 # and raise outside the handler, so the original is not attached as context
                raise ReviewError(f"{self.family} API call failed: {failure}")
            if r.status_code == 400 and attempt == 1 and "response_format" in body:
                body.pop("response_format")     # not every provider accepts JSON mode
                continue
            break
        if r.status_code != 200:
            raise ReviewError(f"{self.family} API returned HTTP {r.status_code}: {str(r.text)[:300].replace(key, '[key]')}")
        try:
            data = r.json()
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ReviewError(f"{self.family} API returned an unexpected response") from e
        return str(text or ""), (str(data.get("model")) if data.get("model") else None), time.time() - started

    def _inline(self, materials: Materials) -> str:
        return INLINE_ACCESS.replace("{materials}", rv.inline_materials(materials, self.max_chars))

    def review(self, materials: Materials, *, round: int, previous: dict | None, rubric_prompt: str) -> dict:
        text, model, seconds = self._chat(rubric_prompt + "\n\n" + self._inline(materials))
        return self._stamp(rv.parse_json_reply(text), model, seconds)

    def meta_review(self, materials: Materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> dict:
        prompt = rv.build_meta_prompt(materials, reviews, rule_preview, previous=previous) + "\n\n" + self._inline(materials)
        text, model, seconds = self._chat(prompt)
        return self._stamp(rv.parse_json_reply(text, require=("recommendation",)), model, seconds)


# =============================================================================== mock
MOCK_PROFILES = {
    # per panel seat: (scores in CRITERIA order, overall)
    "accept": [((7, 7, 8, 7, 7, 8), 7.5), ((7, 7, 7, 6, 7, 7), 7.0), ((7, 8, 8, 7, 7, 7), 7.5)],
    "revise": [((5, 6, 6, 5, 6, 7), 6.0), ((5, 5, 6, 5, 5, 6), 5.5), ((6, 6, 7, 5, 6, 7), 6.5)],
    "reject": [((2, 3, 5, 2, 4, 6), 3.5), ((3, 3, 5, 3, 4, 6), 4.0), ((3, 4, 6, 3, 4, 6), 4.0)],
}
MOCK_FLOWS = {"accept": ("accept", "accept"), "revise": ("revise", "accept"), "reject": ("reject", "reject"),
              "revise-reject": ("revise", "revise"), "reject-accept": ("reject", "accept")}       # (first round, later rounds)


def trace_check(materials: Materials) -> dict:
    """A number check that needs no model: every entry of the study's number trace that names a mean (or a single
    run's value) and the runs it comes from is recomputed from results/runs.jsonl in the review copy and compared.
    `checked` counts the entries compared; an entry whose recomputed value differs is a mismatch."""
    try:
        trace = json.loads(materials.read("paper/number_trace.json") or "{}")
        rows = {}
        for line in materials.read("results/runs.jsonl").splitlines():
            if line.strip():
                row = json.loads(line)
                if isinstance(row, dict) and row.get("run_id"):
                    rows[str(row["run_id"])] = row
    except ValueError:
        return {"status": "pass", "checked": 0, "mismatches": []}
    checked, mismatches = 0, []
    for entry in (trace.get("numbers") or []) if isinstance(trace, dict) else []:
        src = entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(src, dict) or src.get("type") not in ("aggregate", "run") or src.get("stat") not in (None, "", "mean", "value"):
            continue
        values = [(rows.get(str(i)) or {}).get("metrics", {}).get(src.get("metric")) for i in src.get("run_ids") or []]
        if not values or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values) \
                or not isinstance(src.get("value"), (int, float)):
            continue
        mean = sum(values) / len(values)
        checked += 1
        if abs(mean - src["value"]) > 1e-6 * max(1.0, abs(mean)):
            mismatches.append({"claim": f"{entry.get('literal')} ({src.get('metric')}, {src.get('system')}, {src.get('task')})",
                               "paper_value": str(src["value"]), "log_value": f"{mean:.6g}",
                               "where": f"{entry.get('section')}; results/runs.jsonl runs {', '.join(map(str, src.get('run_ids') or []))}"})
    return {"status": "fail" if mismatches else "pass", "checked": checked, "mismatches": mismatches[:50]}


class MockReviewer(_Base):
    """No model: fixed scores. For tests, and for the panel of the demo (`mock`) agent backend, whose
    reviews say in their own text that no model read the paper. Its number check is real, though
    (`trace_check`), unless a fixed one is given."""
    family = "mock"
    access = "none: fixed scores, no model read the paper"
    runs_code = True        # so the mock panel exercises the rule; its reproduction result is a fixed value, like its scores

    def __init__(self, scores: dict | None = None, recommendation: str | None = None, number_check: dict | None = None, *,
                 overall: float | None = None, confidence: int = 3, label: str = "Mock reviewer (no model)", model: str = "none",
                 revised: dict | None = None, error: Exception | None = None, raw: object = None,
                 chair_recommendation: str | None = None, reproduction: dict | None = None):
        self.scores = dict(scores) if scores is not None else {c: 6 for c in rv.CRITERIA}
        self.overall, self.recommendation, self.confidence = overall, recommendation, confidence
        self.number_check = number_check            # None: recompute the traced means from the registry (`trace_check`)
        self.reproduction = reproduction or {"status": "pass", "runs_rerun": 1, "compared": 1, "mismatches": [],
                                             "notes": "Mock reviewer: a fixed value. No code was run."}
        self.label, self.model = label, model
        self.revised = revised or {}                # values used from round 2 on: scores, overall, recommendation, number_check
        self.error, self.raw, self.chair_recommendation = error, raw, chair_recommendation
        self.calls: list[dict] = []                 # what it was asked (tests)

    def available(self, env: dict | None = None) -> bool:
        return True

    def review(self, materials: Materials, *, round: int, previous: dict | None, rubric_prompt: str) -> dict:
        self.calls.append({"kind": "review", "round": round, "previous": previous, "prompt": rubric_prompt})
        if self.error is not None:
            raise self.error
        if self.raw is not None:
            return self.raw if isinstance(self.raw, dict) else rv.parse_json_reply(self.raw)
        use = {"scores": self.scores, "overall": self.overall, "recommendation": self.recommendation,
               "number_check": self.number_check, "reproduction": self.reproduction, **(self.revised if round > 1 else {})}
        if use["number_check"] is None:
            use["number_check"] = trace_check(materials)
        overall = use["overall"] if use["overall"] is not None else sum(use["scores"].values()) / len(use["scores"])
        rec = use["recommendation"] or ("accept" if overall >= 7 else "revise" if overall >= 5 else "reject")
        return {"scores": dict(use["scores"]), "overall": overall, "confidence": self.confidence, "recommendation": rec,
                "summary": "Mock review: no model read this paper. The scores are fixed values that exercise the venue's review "
                           "process (reviews, meta-review, decision, revision round); they say nothing about the paper. The number "
                           "check is real: the means in the study's number trace were recomputed from the run registry. The "
                           "reproduction check is a fixed value: no code was run.",
                "strengths": [], "weaknesses": ["Not assessed: this is a mock review."], "questions": [],
                "required_changes": [] if rec == "accept" else ["Mock required change: none was derived from the paper."],
                "number_check": dict(use["number_check"]), "reproduction": dict(use["reproduction"]),
                "_backend": {"runs_code": True}}

    def meta_review(self, materials: Materials, reviews: list[dict], rule_preview: dict, *, previous: dict | None = None) -> dict:
        self.calls.append({"kind": "meta_review", "reviews": reviews, "rule_preview": rule_preview, "previous": previous})
        if self.error is not None:
            raise self.error
        rec = self.chair_recommendation or rule_preview["rule_decision"]
        return {"recommendation": rec,
                "meta_review": "Mock meta-review: no model read the paper or the reviews. The recommendation repeats the outcome "
                               f"of the venue's rule applied to the mock panel's scores ({rule_preview['rule_decision']}).",
                "reasons": list(rule_preview.get("reasons") or [])[:6], "required_changes": []}


def mock_panel(flow: str = "accept") -> tuple[list[MockReviewer], MockReviewer]:
    """Three mock reviewers and a mock chair. `flow`: accept | revise (revise, then accept in the
    final round) | reject (rejected in both rounds) | revise-reject (revise, then rejected) |
    reject-accept (rejected, then accepted after the revision)."""
    first, later = MOCK_FLOWS.get(flow, MOCK_FLOWS["accept"])
    panel = []
    for i in range(3):
        (s1, o1), (s2, o2) = MOCK_PROFILES[first][i], MOCK_PROFILES[later][i]
        panel.append(MockReviewer(dict(zip(rv.CRITERIA, s1)), overall=o1, label=f"Mock reviewer {i + 1} (no model)",
                                  revised={"scores": dict(zip(rv.CRITERIA, s2)), "overall": o2}))
    return panel, MockReviewer(label="Mock area chair (no model)")


# =============================================================================== the panel
def _make(spec: str, settings, env: dict):
    """A reviewer for `family:model`, and why it cannot be used on this host (None when it can)."""
    family, _, model = spec.strip().partition(":")
    family, model = family.strip().lower(), model.strip()
    try:
        timeout = int(getattr(settings, "review_timeout_s", None) or env.get("RH_REVIEW_TIMEOUT") or DEFAULT_TIMEOUT_S)
    except ValueError:
        timeout = DEFAULT_TIMEOUT_S
    if family == "anthropic":
        r = ClaudeReviewer(model or "opus", getattr(settings, "claude_bin", None) or env.get("RH_CLAUDE_BIN") or "claude", timeout)
        return r, None if r.available(env) else f"the `{Path(r.bin).name}` CLI is not on PATH"
    if family == "openai":
        r = CodexReviewer(None if model in ("", "codex") else model, env.get("RH_CODEX_BIN") or "codex", timeout,
                          env.get("RH_CODEX_EFFORT") or "high")
        if r.available(env):
            return r, None
        if model in ("", "codex") or not env.get("OPENAI_API_KEY"):
            return r, "the `codex` CLI is not on PATH"
        return OpenAICompatibleReviewer("openai", "https://api.openai.com/v1", "OPENAI_API_KEY", model), None
    key = re.sub(r"[^A-Z0-9]+", "_", family.upper())
    base, key_env = API_FAMILIES.get(family, (None, None))
    base, key_env = env.get(f"RH_REVIEW_{key}_BASE_URL") or base, env.get(f"RH_REVIEW_{key}_KEY_ENV") or key_env
    if not base or not key_env:
        return None, f"unknown model family {family!r}"
    if not model:
        return None, f"{family}: no model named"
    r = OpenAICompatibleReviewer(family, base, key_env, model)
    return r, None if r.available(env) else f"{key_env} is not set"


def panel_plan(settings=None, env: dict | None = None) -> list[dict]:
    """Every configured seat (RH_REVIEW_PANEL, then the chair RH_REVIEW_CHAIR) with whether it can be
    used on this host: [{"role", "spec", "family", "model", "available", "reason", "reviewer"}]."""
    e = os.environ if env is None else env
    rows = []
    # the environment first (an operator's override for one command), then the loaded settings, then the defaults
    seats = [("reviewer", s) for s in (e.get("RH_REVIEW_PANEL") or getattr(settings, "review_panel", None) or DEFAULT_PANEL).split(",")
             if s.strip()]
    seats.append(("chair", (e.get("RH_REVIEW_CHAIR") or getattr(settings, "review_chair", None) or DEFAULT_CHAIR).strip()))
    for role, spec in seats:
        reviewer, reason = _make(spec, settings, e)
        family, _, model = spec.strip().partition(":")
        rows.append({"role": role, "spec": spec.strip(), "family": family.strip().lower(), "model": model.strip(),
                     "available": reviewer is not None and reason is None, "reason": reason, "reviewer": reviewer})
    return rows


def build_panel(settings=None, env: dict | None = None) -> tuple[list, object | None]:
    """(panel, chair) for this host.

    With the demo agent backend (`settings.agent_backend == "mock"`): three mock reviewers and a mock
    chair (RH_MOCK_REVIEW picks the flow: accept, the default | revise | reject | revise-reject |
    reject-accept). Otherwise the seats of RH_REVIEW_PANEL (default "anthropic:opus,openai:codex": one
    seat per model family) that are available here (CLI on PATH, API key set), in order; the chair is
    RH_REVIEW_CHAIR (default "anthropic:opus"), its own instance and its own session. If the configured
    chair is unavailable, the first available family of the panel chairs, again as a separate
    instance; with no reviewer at all the chair is None.
    The panel may come back smaller than the venue's minimum: `run_round` refuses to run it."""
    e = os.environ if env is None else env
    if getattr(settings, "agent_backend", None) == "mock":
        return mock_panel((e.get("RH_MOCK_REVIEW") or getattr(settings, "mock_review", None) or "accept").strip().lower())
    plan = panel_plan(settings, e)
    panel = [row["reviewer"] for row in plan if row["role"] == "reviewer" and row["available"]]
    chair_row = plan[-1]
    chair = chair_row["reviewer"] if chair_row["available"] else None
    if chair is None:
        for row in plan[:-1]:
            if row["available"]:
                chair, _ = _make(row["spec"], settings, e)
                break
    return panel, chair
