"""The automatic model fallback (rhweb/agent/fallback.py, docs/MODEL_FALLBACK.md): the subscription's usage credits
first, then the Anthropic key, then OpenAI; back to the subscription when a probe finds it answering; the keys' cost
counted and kept; the executor's status on the admin dashboard."""
from __future__ import annotations

import json
import re
import sys
import threading
import time

import pytest

from rhweb import admin, modelstatus, remote, security
from rhweb.agent import backends, fallback, reviewers
from rhweb.agent.backends import ClaudeBackend, ModelUnavailable, RunContext

KEY = "sk-ant-test-fallback-key-0123456789"
TOKEN = "executor-test-token-" + "x" * 30
HARNESS_DATA = __import__("pathlib").Path(__file__).resolve().parent.parent / "data"


@pytest.fixture
def switch(tmp_path, monkeypatch):
    """A fresh switch kept in this test's folder, with the fallback key set and no OpenAI key."""
    monkeypatch.delenv("RH_MODEL_AUTH", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_FALLBACK_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_FALLBACK_API_KEY", KEY)
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")            # hosts without sandbox-exec
    sw = fallback.SWITCH
    saved = (sw.path, sw.state, sw.prober, sw.probing)
    sw.path, sw.state, sw.prober, sw.probing = None, fallback._blank(), None, False
    sw.configure(tmp_path / "state")
    yield sw
    sw.path, sw.state, sw.prober, sw.probing = saved


def fake_cli(tmp_path, body: str):
    """A stand-in `claude`: `body` is Python that sees `key` (the ANTHROPIC_API_KEY it was given, or ''), `env`,
    `prompt` and `out(obj)` (one JSON line)."""
    script = tmp_path / "fake_claude.py"
    script.write_text("import json, os, sys\n"
                      "env = dict(os.environ)\nkey = env.get('ANTHROPIC_API_KEY', '')\n"
                      "prompt = sys.argv[sys.argv.index('-p') + 1] if '-p' in sys.argv and len(sys.argv) > sys.argv.index('-p') + 1 "
                      "and not sys.argv[sys.argv.index('-p') + 1].startswith('--') else sys.stdin.read()\n"
                      "out = lambda o: print(json.dumps(o), flush=True)\n"
                      f"log = {str(tmp_path / 'calls.jsonl')!r}\n"
                      "open(log, 'a').write(json.dumps({'key': key, 'oauth': 'CLAUDE_CODE_OAUTH_TOKEN' in env, "
                      "'scrub': env.get('CLAUDE_CODE_SUBPROCESS_ENV_SCRUB'), 'fallback_var': 'ANTHROPIC_FALLBACK_API_KEY' in env, "
                      "'prompt': prompt[:4000], 'tail': prompt[-800:]}) + '\\n')\n" + body)
    exe = tmp_path / "claude"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(0o755)
    return exe


def calls(tmp_path) -> list[dict]:
    p = tmp_path / "calls.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


# ------------------------------------------------------------------ recognising a limit
def test_only_the_tiers_own_refusals_count_as_a_reason_to_move_on():
    for text in ("You've hit your limit · resets 3pm (America/Indiana/Indianapolis)", "Claude AI usage limit reached|1791997200",
                 "You\u2019ve hit your weekly limit", "Your weekly limit reached, try later"):
        assert fallback.classify(text, fallback.SUBSCRIPTION) == "limit", text
    assert fallback.classify("OAuth token has expired. Please run /login", fallback.SUBSCRIPTION) == "login"
    assert fallback.classify("Credit balance is too low to access the Anthropic API", fallback.ANTHROPIC) == "credit"
    assert fallback.classify("invalid x-api-key", fallback.ANTHROPIC) == "key"
    for text in ("API Error: 529 overloaded", "the run timed out", "Error: ENOENT", "API Error: 429 rate_limit_error"):
        assert fallback.classify(text, fallback.SUBSCRIPTION) is None and fallback.classify(text, fallback.ANTHROPIC) is None
    assert fallback.reset_epoch("Claude AI usage limit reached|1791997200") == 1791997200.0


# ------------------------------------------------------------------ the switch
def test_a_limit_moves_the_host_to_the_key_and_a_probe_brings_it_back(switch, tmp_path, monkeypatch):
    assert switch.mode() == fallback.SUBSCRIPTION
    reset = time.time() + 3600
    assert switch.limit_hit(fallback.SUBSCRIPTION, "limit", "You've hit your limit", reset) == fallback.ANTHROPIC
    assert switch.mode() == fallback.ANTHROPIC and switch.claude_mode() == fallback.ANTHROPIC
    ev = switch.state["last_switch"]
    assert ev["from"] == "subscription" and ev["to"] == "anthropic_api" and "usage limit" in ev["reason"]
    assert switch.state["next_probe"] >= time.time() + 290          # not every second; and the reset is an hour away
    # a second call that saw the same limit later does not switch again or lose the history
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "again", reset)
    assert len(switch.state["history"]) == 1
    # kept on disk: a restart starts on the key, with the same record
    again = fallback.Switch()
    again.configure(tmp_path / "state")
    assert again.state["mode"] == fallback.ANTHROPIC and again.state["last_switch"]["at"] == ev["at"]
    # the probe: refused -> stays; answered -> back on the subscription
    switch.prober = lambda: (False, "You've hit your limit", None)
    assert switch.probe() is False and switch.mode() == fallback.ANTHROPIC
    switch.prober = lambda: (True, "answered", {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.02, "resetsAt": 1}}})
    assert switch.probe() is True and switch.mode() == fallback.SUBSCRIPTION
    assert switch.state["last_switch"]["to"] == "subscription" and switch.state["subscription"]["five_hour"]["utilization"] == 0.02
    assert switch.state["next_probe"] is None


def test_the_probe_runs_only_when_due(switch, monkeypatch):
    ran = []
    switch.prober = lambda: (ran.append(1), (True, "answered", None))[1]
    assert not switch.probe_due()                                     # on the subscription an ordinary call never probes
    assert switch.probe_due(meter=True)                               # the executor's status loop does, for the meter
    switch.state["subscription"]["measured_at"] = time.time()
    assert not switch.probe_due(meter=True)                           # not with a fresh meter
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "x", None)
    assert not switch.probe_due()                                     # just switched: the next probe is minutes away
    switch.state["next_probe"] = time.time() - 1
    assert switch.probe_due() and switch.maybe_probe()
    end = time.time() + 5
    while switch.state["mode"] != fallback.SUBSCRIPTION and time.time() < end:
        time.sleep(0.02)
    assert ran and switch.state["mode"] == fallback.SUBSCRIPTION


def test_when_every_key_is_refused_the_work_waits_and_a_refused_key_is_skipped(switch, monkeypatch):
    assert switch.limit_hit(fallback.SUBSCRIPTION, "limit", "x") == fallback.ANTHROPIC
    assert switch.limit_hit(fallback.ANTHROPIC, "credit", "Credit balance is too low") is None
    assert switch.mode() == fallback.WAITING and switch.state["blocked"]["anthropic_api"]["kind"] == "credit"
    with pytest.raises(ModelUnavailable):
        switch.claude_mode()
    # an OpenAI key: the short calls go there; a study still cannot run on it, so it waits
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    assert switch.mode() == fallback.OPENAI
    with pytest.raises(ModelUnavailable):
        switch.claude_mode()


def test_rh_model_auth_api_turns_the_switch_off(switch, monkeypatch):
    monkeypatch.setenv("RH_MODEL_AUTH", "api")
    switch.state["mode"] = fallback.ANTHROPIC
    assert switch.mode() == fallback.SUBSCRIPTION and switch.snapshot()["fallback_enabled"] is False


def test_spend_is_counted_with_claude_codes_figure_or_an_estimate(switch):
    switch.spend(fallback.ANTHROPIC, {"input_tokens": 10, "output_tokens": 100, "cache_read_input_tokens": 1000}, 0.25, "claude-opus-5-5")
    switch.spend(fallback.ANTHROPIC, {"input_tokens": 1_000_000, "output_tokens": 0}, None, "claude-sonnet-5-5")
    sp = switch.state["spend"]["anthropic_api"]
    assert sp["calls"] == 2 and sp["output_tokens"] == 100 and sp["cache_read_tokens"] == 1000
    assert sp["cost_usd"] == pytest.approx(2.25) and sp["estimated_usd"] == pytest.approx(2.0)      # Sonnet: $2 per million in
    switch.spend(fallback.SUBSCRIPTION, {"output_tokens": 5}, 9.0)                                    # the plan is not counted
    assert switch.state["spend"]["anthropic_api"]["calls"] == 2
    snap = json.dumps(switch.snapshot())
    assert KEY not in snap and switch.snapshot()["keys"] == {"anthropic": True, "openai": False}


# ------------------------------------------------------------------ what a model process is given
def test_the_key_goes_to_the_cli_alone_and_never_to_the_code_it_runs(switch, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-login")
    sub = backends._claude_env(model=True)
    assert "ANTHROPIC_API_KEY" not in sub and sub.get("CLAUDE_CODE_OAUTH_TOKEN") == "oauth-login"
    on_key = backends._claude_env(model=True, auth=fallback.ANTHROPIC)
    assert on_key["ANTHROPIC_API_KEY"] == KEY and "CLAUDE_CODE_OAUTH_TOKEN" not in on_key
    if not sys.platform.startswith("linux"):
        assert on_key["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"     # the agent's shell commands do not inherit the key
    for env in (sub, on_key, backends._claude_env(), backends._claude_env(auth=fallback.ANTHROPIC), backends.harness_env()):
        assert "ANTHROPIC_FALLBACK_API_KEY" not in backends._claude_env(env) and KEY not in json.dumps(backends._claude_env(env))
    assert KEY not in json.dumps(backends._claude_env(auth=fallback.ANTHROPIC))     # not the model CLI: nothing
    rev = reviewers.reviewer_env(None, "ANTHROPIC_API_KEY", fallback.ANTHROPIC)
    assert rev["ANTHROPIC_API_KEY"] == KEY and "ANTHROPIC_API_KEY" not in reviewers.reviewer_env(None, "ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_FALLBACK_API_KEY")
    with pytest.raises(ModelUnavailable):
        backends._claude_env(model=True, auth=fallback.ANTHROPIC)


# ------------------------------------------------------------------ the calls
LIMITED_OR_OK = """
if not key:
    out({'type': 'result', 'is_error': True, 'result': "You've hit your limit \\u00b7 resets 3pm"})
    sys.exit(1)
out({'type': 'result', 'is_error': False, 'result': '{"field": "ml", "questions": []}', 'total_cost_usd': 0.0123,
     'usage': {'input_tokens': 12, 'output_tokens': 34, 'cache_read_input_tokens': 500, 'cache_creation_input_tokens': 0},
     'modelUsage': {'claude-sonnet-5-5': {'outputTokens': 34}}})
"""


def test_a_short_call_that_hits_the_limit_is_answered_at_once_on_the_key(switch, tmp_path):
    exe = fake_cli(tmp_path, LIMITED_OR_OK)
    got = ClaudeBackend(str(exe))._ask("a question")
    assert got == {"field": "ml", "questions": []}
    seen = calls(tmp_path)
    assert [c["key"] for c in seen] == ["", KEY]                      # the subscription first, then the key
    assert not any(c["fallback_var"] for c in seen) and not seen[1]["oauth"]
    assert switch.state["mode"] == fallback.ANTHROPIC
    sp = switch.state["spend"]["anthropic_api"]
    assert sp["calls"] == 1 and sp["cost_usd"] == pytest.approx(0.0123) and sp["output_tokens"] == 34
    assert "claude-sonnet-5-5" in sp["by_model"]
    # the next call goes straight to the key
    ClaudeBackend(str(exe))._ask("another")
    assert [c["key"] for c in calls(tmp_path)][2:] == [KEY]


def test_an_ordinary_failure_is_not_retried_on_the_key(switch, tmp_path):
    exe = fake_cli(tmp_path, "out({'type': 'result', 'is_error': True, 'result': 'API Error: 500 internal'})\nsys.exit(1)\n")
    with pytest.raises(backends.AgentError):
        ClaudeBackend(str(exe))._ask("a question")
    assert len(calls(tmp_path)) == 1 and switch.state["mode"] == fallback.SUBSCRIPTION


def test_with_no_key_left_the_call_waits_instead_of_failing_the_work(switch, tmp_path):
    exe = fake_cli(tmp_path, "out({'type': 'result', 'is_error': True, 'result': \"You've hit your limit\" if not key else "
                             "'Credit balance is too low to access the Anthropic API'})\nsys.exit(1)\n")
    with pytest.raises(ModelUnavailable):
        ClaudeBackend(str(exe))._ask("a question")
    assert [c["key"] for c in calls(tmp_path)] == ["", KEY] and switch.state["mode"] == fallback.WAITING


STREAM = """
if not key:
    out({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected', 'resetsAt': 1791997200,
         'unifiedWindows': {'five_hour': {'utilization': 1.0, 'resetsAt': 1791997200}, 'seven_day': {'utilization': 0.61, 'resetsAt': 1792263600}}}})
    out({'type': 'result', 'is_error': True, 'result': 'Claude AI usage limit reached|1791997200'})
    sys.exit(1)
out({'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'content': [{'type': 'text', 'text': 'working'}],
     'usage': {'input_tokens': 5, 'output_tokens': 50}}})
out({'type': 'result', 'is_error': False, 'result': 'PIPELINE_RESULT: {"status": "done", "summary": "ok"}', 'total_cost_usd': 1.5,
     'usage': {'input_tokens': 5, 'output_tokens': 50}, 'modelUsage': {'claude-opus-5-5': {'outputTokens': 50}}})
"""


def run_ctx(tmp_path, events):
    data = tmp_path / "data"
    ws = data / "workspaces" / "tester" / "study"
    ws.mkdir(parents=True)
    backends.protect(security.protected_paths(data))
    return RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="Stemma",
                      emit=lambda kind, msg, phase=None: events.append((kind, msg)), transcript=tmp_path / "logs" / "p1.agent.jsonl")


def test_a_study_cut_off_by_the_limit_continues_on_the_key_from_where_it_was(switch, tmp_path):
    exe = fake_cli(tmp_path, STREAM)
    events: list = []
    try:
        ctx = run_ctx(tmp_path, events)
        assert ClaudeBackend(str(exe), "opus").run(ctx) == {"status": "done", "summary": "ok"}
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))
    seen = calls(tmp_path)
    assert [c["key"] for c in seen] == ["", KEY]
    assert "interrupted earlier" not in seen[0]["tail"] and "interrupted earlier" in seen[1]["tail"]     # resumed, not redone
    assert not any(k == "error" for k, _ in events)                   # the owner sees no limit error in the activity log
    assert switch.state["mode"] == fallback.ANTHROPIC
    sub = switch.state["subscription"]
    assert sub["status"] == "limited" and sub["five_hour"]["utilization"] == 1.0 and sub["seven_day"]["utilization"] == 0.61
    sp = switch.state["spend"]["anthropic_api"]
    assert sp["calls"] == 1 and sp["cost_usd"] == pytest.approx(1.5)


def test_a_run_on_the_key_that_was_cut_off_is_still_counted(switch, tmp_path):
    exe = fake_cli(tmp_path, "out({'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'content': [], "
                             "'usage': {'input_tokens': 1000000, 'output_tokens': 0}}})\nsys.exit(3)\n")
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "x")
    try:
        ctx = run_ctx(tmp_path, [])
        with pytest.raises(backends.AgentError):
            ClaudeBackend(str(exe), "opus").run(ctx)
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))
    sp = switch.state["spend"]["anthropic_api"]
    assert sp["calls"] == 1 and sp["estimated_usd"] == pytest.approx(4.0)       # Opus 5.5: $4 per million in, estimated


def test_the_probe_reads_the_meter_and_sees_a_refusal(switch, tmp_path):
    ok = fake_cli(tmp_path, "out({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed', 'unifiedWindows': "
                            "{'seven_day': {'utilization': 0.4, 'resetsAt': 1}}}})\nout({'type': 'result', 'is_error': False, 'result': 'OK'})\n")
    answered, detail, info = backends.probe_subscription(str(ok))
    assert answered and info["unifiedWindows"]["seven_day"]["utilization"] == 0.4
    assert calls(tmp_path)[-1]["key"] == ""                           # the probe asks the subscription, never the key
    no = fake_cli(tmp_path, STREAM)
    answered, detail, info = backends.probe_subscription(str(no))
    assert not answered and "usage limit" in detail and info["status"] == "rejected"


def test_the_openai_tier_answers_short_calls_and_counts_them(switch, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")

    class R:
        def __init__(self, code, body):
            self.status_code, self.body = code, body

        def json(self):
            return self.body
    sent = []
    ok = lambda url, **kw: (sent.append((url, kw)), R(200, {"model": "gpt-5", "choices": [{"message": {"content": "hi"}}],
                                                           "usage": {"prompt_tokens": 100, "completion_tokens": 20}}))[1]
    assert fallback.openai_chat("hello", post=ok) == "hi"
    assert sent[0][1]["headers"]["Authorization"] == "Bearer sk-openai-test" and sent[0][1]["json"]["model"] == "gpt-5"
    sp = switch.state["spend"]["openai"]
    assert sp["calls"] == 1 and sp["input_tokens"] == 100 and sp["output_tokens"] == 20 and sp["estimated_usd"] > 0
    broke = lambda url, **kw: R(429, {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}})
    with pytest.raises(fallback.LimitHit) as e:
        fallback.openai_chat("hello", post=broke)
    assert e.value.kind == "credit"


# ------------------------------------------------------------------ the executor and the site
class FakeSite:
    def __init__(self):
        self.name, self.released, self.finished, self.statuses = "box", [], [], []

    def beat(self, *a):
        return True

    def release(self, jid, lease):
        self.released.append(jid)

    def done(self, jid, lease, ok, result=None, error=""):
        self.finished.append((jid, ok, error))

    def model_status(self, st):
        self.statuses.append(st)


def test_the_executor_gives_work_back_untouched_when_no_model_is_there(switch, tmp_path):
    from rhweb.config import load_settings
    from rhweb.executor import Executor

    class NoModel:
        def clarify(self, seed, classes=None):
            raise ModelUnavailable("no model")
    s = load_settings({"RH_DATA_DIR": str(tmp_path / "box"), "RH_AGENT": "mock"})
    site = FakeSite()
    ex = Executor(s, site, backend=NoModel())
    # in a thread of its own, as the executor runs it (the thread that works a job counts as the executor's)
    t = threading.Thread(target=ex._work, args=({"id": "a" * 32, "kind": "clarify", "args": {"seed": "x"}, "lease": "L"}, "light"),
                         kwargs={"counted": False})
    t.start()
    t.join(30)
    assert site.released == ["a" * 32] and site.finished == []        # back in line, not failed
    assert ex.held["light"] > time.time() + 30 and "clarify" not in ex._free_kinds() and "run" in ex._free_kinds()
    # the status goes to the site, and again only when it changed
    assert ex.report_status() and not ex.report_status()
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "x")
    assert ex.report_status() and site.statuses[-1]["mode"] == "anthropic_api" and KEY not in json.dumps(site.statuses)


@pytest.fixture
def remote_site(make_client):
    """A site whose model work goes to an executor; this process refuses local model work while it lives."""
    yield make_client
    backends.refuse_local(None)


def test_the_site_keeps_the_executors_status_and_the_dashboard_shows_it(remote_site, settings, switch):
    make_client = remote_site
    c = make_client(executor="remote", executor_token_sha256=remote.token_hash(TOKEN), admin_host="admin.example.org",
                    admin_pass_hash=admin.hash_passphrase("k7mpq-x2hnd-wr4tz-9bcfy", n=2 ** 14), public_url="https://stemma.example")
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "You've hit your limit", time.time() + 7200)
    switch.meter({"status": "rejected", "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": time.time() + 7200},
                                                           "seven_day": {"utilization": 0.42, "resetsAt": time.time() + 86400}}})
    switch.spend(fallback.ANTHROPIC, {"input_tokens": 1200, "output_tokens": 300}, 0.37, "claude-opus-5-5")
    body = {"executor": "mac", "status": switch.snapshot()}
    assert c.post("/internal/executor/model-status", json=body).status_code == 404                     # no token: no such address
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/internal/executor/model-status", json={"executor": "mac", "status": "x"}, headers=auth).status_code == 400
    assert c.post("/internal/executor/model-status", json=body, headers=auth).status_code == 200
    kept = modelstatus.load(settings.data_dir)
    assert kept["mac"]["status"]["mode"] == "anthropic_api" and KEY not in json.dumps(kept)
    # hostile values are kept as plain, bounded data and escaped on the page
    evil = dict(body["status"], label="<script>alert(1)</script>" + "x" * 1000)
    assert c.post("/internal/executor/model-status", json={"executor": "mac", "status": evil}, headers=auth).status_code == 200
    c.base_url = "https://testserver"
    h = {"host": "admin.example.org"}
    page = c.get("/login", headers=h)
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    c.post("/login", data={"csrf": csrf, "passphrase": "k7mpq-x2hnd-wr4tz-9bcfy"}, headers={**h, "origin": "https://admin.example.org"},
           follow_redirects=False)
    ov = c.get("/", headers=h)
    assert ov.status_code == 200 and "Model access" in ov.text
    assert "Anthropic API key" in ov.text and "100% used" in ov.text and "42% used" in ov.text
    assert "$0.37" in ov.text and "usage limit reached" in ov.text and "mac" in ov.text
    assert "<script>alert(1)</script>" not in ov.text and "&lt;script&gt;" in ov.text
    assert "OPENAI_FALLBACK_API_KEY" in ov.text                      # tells the owner the OpenAI fallback is not set up


# ------------------------------------------------------------------ review round 1
def test_a_late_refusal_of_a_tier_the_host_already_left_changes_nothing(switch):
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "x")
    switch.prober = lambda: (True, "answered", None)
    switch.probe()                                                    # back on the subscription
    assert switch.limit_hit(fallback.ANTHROPIC, "credit", "Credit balance is too low") is None
    assert switch.mode() == fallback.SUBSCRIPTION                     # the study still running on the key does not take the host down
    assert switch.state["blocked"]["anthropic_api"]["kind"] == "credit"
    started = time.time()
    switch.limit_hit(fallback.SUBSCRIPTION, "limit", "y")
    switch.ok(fallback.SUBSCRIPTION, started=started - 60)            # a call that began before the limit: no flip back
    assert switch.state["mode"] != fallback.SUBSCRIPTION


def test_with_rh_model_auth_api_errors_stay_errors(switch, tmp_path, monkeypatch):
    monkeypatch.setenv("RH_MODEL_AUTH", "api")
    exe = fake_cli(tmp_path, "out({'type': 'result', 'is_error': True, 'result': 'Invalid API key \\u00b7 Please run /login'})\nsys.exit(1)\n")
    with pytest.raises(backends.AgentError) as e:
        ClaudeBackend(str(exe))._ask("a question")
    assert not isinstance(e.value, ModelUnavailable) and len(calls(tmp_path)) == 1
    assert switch.state["mode"] == fallback.SUBSCRIPTION and switch.state["history"] == []


def test_a_refusal_carried_by_extra_usage_is_not_a_limit(switch, tmp_path):
    assert not fallback.refused({"status": "rejected", "isUsingOverage": True}) and fallback.refused({"status": "rejected"})
    exe = fake_cli(tmp_path, "out({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected', 'isUsingOverage': True}})\n"
                             "out({'type': 'result', 'is_error': False, 'result': 'PIPELINE_RESULT: {\"status\": \"done\", \"summary\": \"ok\"}'})\n")
    try:
        ctx = run_ctx(tmp_path, [])
        assert ClaudeBackend(str(exe), "opus").run(ctx) == {"status": "done", "summary": "ok"}
    finally:
        backends.protect(security.protected_paths(HARNESS_DATA))
    assert len(calls(tmp_path)) == 1 and switch.state["mode"] == fallback.SUBSCRIPTION


def test_the_limit_notice_is_not_shown_to_the_owner(switch, tmp_path):
    events: list = []
    ctx = RunContext(project_id="p", seed="s", brief={}, workspace=tmp_path, python=sys.executable, brand="S",
                     emit=lambda kind, msg, phase=None: events.append((kind, msg)))
    seen = {"auth": fallback.SUBSCRIPTION, "limit": None, "usage": {}, "result": None}
    ClaudeBackend._handle({"type": "assistant", "message": {"content": [{"type": "text", "text": "You've hit your limit · resets 3pm"}]}},
                          ctx, "", seen)
    ClaudeBackend._handle({"type": "assistant", "message": {"content": [{"type": "text", "text": "Training the model now."}]}}, ctx, "", seen)
    assert events == [("say", "Training the model now.")]


def test_openai_refusals_keep_no_part_of_the_key(switch, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-abcdefghijklmnop")

    class R:
        status_code = 401

        def json(self):
            return {"error": {"message": "Incorrect API key provided: sk-proj-ab***mnop", "code": "invalid_api_key"}}
    with pytest.raises(fallback.LimitHit) as e:
        fallback.openai_chat("hi", post=lambda url, **kw: R())
    assert e.value.kind == "key" and "sk-proj" not in e.value.detail


def test_a_malformed_status_shows_blanks_not_an_error_page(settings, monkeypatch):
    modelstatus.store(settings.data_dir, "box", {"mode": "anthropic_api", "keys": "yes", "spend": {"anthropic_api": {"cost_usd": "lots", "calls": [1]}},
                                                 "subscription": {"status": {"x": 1}, "five_hour": {"utilization": "full"}},
                                                 "history": "none", "last_switch": 5, "since": "today"})
    monkeypatch.setattr(settings, "executor", "remote")
    [e] = modelstatus.view(settings)
    assert e["spend"]["anthropic_api"]["cost_usd"] == 0 and e["s"]["keys"] == {"anthropic": False, "openai": False}
    assert e["sub"]["status"] == "unknown" and e["windows"] == [] and e["s"]["history"] == [] and e["s"]["last_switch"] is None


def test_with_no_fallback_key_the_switch_is_off_and_failures_are_what_they_were(switch, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_FALLBACK_API_KEY")
    assert not switch.enabled() and "no fallback key" in switch.snapshot()["fallback_off"]
    exe = fake_cli(tmp_path, LIMITED_OR_OK)
    with pytest.raises(backends.AgentError) as e:
        ClaudeBackend(str(exe))._ask("a question")
    assert not isinstance(e.value, ModelUnavailable) and len(calls(tmp_path)) == 1 and switch.state["history"] == []


def test_a_damaged_state_file_counts_from_zero_and_breaks_nothing(switch, tmp_path):
    p = tmp_path / "state" / "model_fallback.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"mode": "anthropic_api", "spend": {"anthropic_api": {"calls": "x", "cost_usd": [1], "by_model": {"m": "y"}}},
                             "blocked": {"openai": "z"}, "history": ["bad", {"at": 1, "from": "subscription", "to": "anthropic_api"}],
                             "subscription": {"blocked_until": "soon"}}))
    sw = fallback.Switch()
    sw.configure(tmp_path / "state")
    sw.spend(fallback.ANTHROPIC, {"input_tokens": 1, "output_tokens": 1}, 0.5, "claude-opus-5-5")
    assert sw.state["spend"]["anthropic_api"]["calls"] == 1 and sw.state["mode"] == "anthropic_api"
    assert sw.state["blocked"] == {} and len(sw.state["history"]) == 1 and sw.usable(fallback.OPENAI) is False


def test_times_no_clock_can_show_are_blanks_on_the_dashboard(remote_site, settings, switch):
    c = remote_site(executor="remote", executor_token_sha256=remote.token_hash(TOKEN), admin_host="admin.example.org",
                    admin_pass_hash=admin.hash_passphrase("k7mpq-x2hnd-wr4tz-9bcfy", n=2 ** 14), public_url="https://stemma.example")
    st = switch.snapshot()
    st.update(since=1e14, next_probe=-1e14, last_switch={"at": 1e12, "from": "subscription", "to": "anthropic_api", "reason": "r"},
              history=[{"at": 1e14, "from": "a", "to": "b"}, {"at": 1e14, "from": "b", "to": "c"}], last_probe={"at": -5e13, "ok": False, "detail": "x"},
              mode="anthropic_api", subscription={"measured_at": 1e14, "blocked_until": 1e14, "five_hour": {"utilization": 0.5, "resets_at": 1e14}})
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post("/internal/executor/model-status", json={"executor": "mac", "status": st}, headers=auth).status_code == 200
    c.base_url = "https://testserver"
    h = {"host": "admin.example.org"}
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/login", headers=h).text).group(1)
    c.post("/login", data={"csrf": csrf, "passphrase": "k7mpq-x2hnd-wr4tz-9bcfy"}, headers={**h, "origin": "https://admin.example.org"},
           follow_redirects=False)
    ov = c.get("/", headers=h)
    assert ov.status_code == 200 and "Model access" in ov.text and "50% used" in ov.text


def test_nan_or_infinity_in_the_state_file_load_as_zeros(switch, tmp_path):
    p = tmp_path / "state" / "model_fallback.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"spend": {"anthropic_api": {"calls": NaN, "input_tokens": Infinity, "cost_usd": -Infinity, "by_model": {"m": {"calls": NaN}}}}}')
    sw = fallback.Switch()
    sw.configure(tmp_path / "state")
    sp = sw.state["spend"]["anthropic_api"]
    assert sp["calls"] == 0 and sp["input_tokens"] == 0 and sp["cost_usd"] == 0 and sp["by_model"]["m"]["calls"] == 0


def test_no_value_an_executor_sends_takes_the_overview_down(remote_site, settings, switch, monkeypatch):
    c = remote_site(executor="remote", executor_token_sha256=remote.token_hash(TOKEN), admin_host="admin.example.org",
                    admin_pass_hash=admin.hash_passphrase("k7mpq-x2hnd-wr4tz-9bcfy", n=2 ** 14), public_url="https://stemma.example")
    auth = {"Authorization": f"Bearer {TOKEN}"}
    c.base_url = "https://testserver"
    h = {"host": "admin.example.org"}
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/login", headers=h).text).group(1)
    c.post("/login", data={"csrf": csrf, "passphrase": "k7mpq-x2hnd-wr4tz-9bcfy"}, headers={**h, "origin": "https://admin.example.org"},
           follow_redirects=False)
    odd = [["x"], {"a": 1}, 1e307, True, None, "s"]
    for v in odd:
        st = {"mode": v, "label": v, "last_switch": {"at": time.time(), "from": v, "to": v, "reason": v}, "history": [{"at": v, "from": v, "to": v}],
              "blocked": {"openai": {"kind": v}}, "last_probe": {"at": v, "ok": v, "detail": v}, "keys": v,
              "subscription": {"status": v, "five_hour": {"utilization": v if not isinstance(v, str) else 1e307}}, "spend": {"anthropic_api": {"calls": v}}}
        assert c.post("/internal/executor/model-status", json={"executor": "mac", "status": st}, headers=auth).status_code == 200
        ov = c.get("/", headers=h)
        assert ov.status_code == 200 and "Model access" in ov.text, v
    # a damaged file, and a panel that fails for any other reason: the Overview still answers
    (settings.data_dir / "model_status.json").write_text('{"mac": 5, "box": {"status": 5, "received": "x"}}')
    assert c.get("/", headers=h).status_code == 200
    monkeypatch.setattr(modelstatus, "view", lambda s: 1 / 0)
    ov = c.get("/", headers=h)
    assert ov.status_code == 200 and "could not be read" in ov.text
