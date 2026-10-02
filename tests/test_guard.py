"""The study agent runs model-written shell commands. These tests pin the guard that keeps a stray
`pkill -f <short pattern>` (it happened: the pattern was "cat") from reaching anything outside the study."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

import pytest

from rhweb.agent import backends
from rhweb.agent.backends import AgentError, ClaudeBackend, ensure_rh_shim, guarded, signal_guard

needs_guard = pytest.mark.skipif(not signal_guard(), reason="no kernel signal guard on this platform")


def alive(proc: subprocess.Popen) -> bool:
    return proc.poll() is None


@needs_guard
def test_guard_blocks_signals_to_processes_outside_the_study():
    marker = f"rh-guard-decoy-{uuid.uuid4().hex}"
    decoy = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep(120)  # {marker}"])   # stands in for someone else's program
    try:
        script = (f"kill {decoy.pid}; kill -9 {decoy.pid}; /usr/bin/pkill -f {marker}; /usr/bin/pkill -9 -f {marker}; "
                  f"kill -0 {decoy.pid} && echo REACHED; "
                  "sleep 30 & own=$!; kill $own && wait $own; echo own-child-exit=$?")
        r = subprocess.run(guarded(["/bin/sh", "-c", script]), capture_output=True, text=True, timeout=60)
        time.sleep(0.5)
        assert alive(decoy), "a guarded command killed a process outside its sandbox"
        assert "REACHED" not in r.stdout
        assert "own-child-exit=143" in r.stdout          # it can still stop what it started (SIGTERM = 128 + 15)
    finally:
        decoy.kill()
        decoy.wait()


@needs_guard
def test_two_studies_cannot_signal_each_other():
    a = subprocess.Popen(guarded(["/bin/sh", "-c", "sleep 120"]))
    try:
        time.sleep(0.5)
        r = subprocess.run(guarded(["/bin/sh", "-c", f"kill {a.pid} 2>&1; echo rc=$?"]), capture_output=True, text=True, timeout=30)
        time.sleep(0.3)
        assert alive(a) and "rc=1" in r.stdout
    finally:
        a.kill()
        a.wait()


def test_kill_by_pattern_tools_are_replaced_on_the_agent_path(tmp_path):
    ensure_rh_shim(tmp_path, sys.executable)
    for tool in ("pkill", "killall"):
        r = subprocess.run([tool, "-f", "cat"], capture_output=True, text=True, env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
        assert r.returncode == 1 and "not available here" in r.stderr and "PID" in r.stderr


def test_agent_command_is_always_guarded_or_refused(monkeypatch):
    b = ClaudeBackend("claude")
    if signal_guard():
        cmd = b.run_command("study")
        assert cmd[: len(signal_guard())] == signal_guard() and cmd[len(signal_guard())] == "claude"
    # a host without a guard refuses to run model-written commands unless the operator opts in
    monkeypatch.setattr(backends, "signal_guard", lambda: [])
    monkeypatch.delenv("RH_ALLOW_UNGUARDED", raising=False)
    with pytest.raises(AgentError, match="no process guard"):
        b.run_command("study")
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    assert b.run_command("study")[0] == "claude"


def test_prompt_tells_the_agent_not_to_kill_by_pattern():
    text = (backends.PROMPTS / "quick_study.md").read_text()
    assert "pkill" in text and "by the PID" in text
