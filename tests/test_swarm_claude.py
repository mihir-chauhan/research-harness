"""The model backend as a swarm (RH_SWARM=on), with a stand-in CLI: stage A starts the swarm, every round is its own
session in its agent's worktree (scored by the platform, not by the session), stage C writes the paper; the model usage
of the parallel sessions is added up, and the owner's direction is taken between rounds."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rh import swarm as engine
from rh.paths import ProjectPaths
from rhweb import security
from rhweb.agent import backends, fallback
from rhweb.agent.backends import ClaudeBackend, RunContext

ROOT = Path(__file__).resolve().parent.parent
RUN = """import json, os, sys
X = {x}
out = sys.argv[sys.argv.index("--out") + 1]
json.dump({{"loss": (X - 5) ** 2 + 1.0}}, open(out, "w"))
"""
FAKE = r'''
import re, subprocess
def say(text, cost):
    out({'type': 'assistant', 'message': {'id': 'm' + str(abs(hash(text)) % 99999), 'model': 'claude-opus-5-5',
         'content': [{'type': 'text', 'text': text}], 'usage': {'input_tokens': 5, 'output_tokens': 50}}})
    out({'type': 'result', 'is_error': False, 'result': text, 'total_cost_usd': cost,
         'usage': {'input_tokens': 5, 'output_tokens': 50}, 'modelUsage': {'claude-opus-5-5': {'outputTokens': 50}}})
if 'SWARM_CHANGE' in prompt and 'agent a' in prompt:
    x = 3 if 'Theory guided' in prompt else 8         # one bias moves toward the optimum, the others away from it
    if 'Steered' in prompt:
        x = 5
    open('method/run.py', 'w').write(open('TEMPLATE_PATH').read().replace('{x}', str(x)).replace('{{', '{').replace('}}', '}'))
    say('done. SWARM_CHANGE: {"change": "X to %d", "family": "tune"}' % x, 0.5)
elif 'This study runs as a swarm' in prompt:
    r = subprocess.run([sys.executable, '-m', 'rh.cli', 'swarm', 'init', '--metric', 'loss', '--task', 'toy', '--seeds', '0,1',
                        '--lock', 'data/test.csv', '--name', 'Ours', '--agents', '3', '--biases', 'mechanism,theory,contrarian',
                        '--rounds', '6', '--parallel', '2', '--lower', '--', sys.executable, 'method/run.py', '--seed', '{seed}',
                        '--out', '{out}'], capture_output=True, text=True)
    say('PIPELINE_RESULT: {"status": "swarm_ready", "summary": "ready"}' if r.returncode == 0 else 'failed ' + r.stdout + r.stderr, 1.0)
elif 'The swarm has finished' in prompt:
    say('PIPELINE_RESULT: {"status": "done", "summary": "paper written"}', 2.0)
else:
    say('PIPELINE_RESULT: {"status": "done", "summary": "single agent"}', 1.0)
'''


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from test_model_fallback import fake_cli
    monkeypatch.setenv("RH_ALLOW_UNGUARDED", "1")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.delenv("ANTHROPIC_FALLBACK_API_KEY", raising=False)
    sw = fallback.SWITCH
    sw.configure(tmp_path / "state")
    data = tmp_path / "data"
    ws = data / "workspaces" / "tester" / "study"
    ws.parent.mkdir(parents=True)
    subprocess.run([sys.executable, "-m", "rh.cli", "init", "Swarm", "--direction", "d", "--path", str(ws), "--profile", "quick"],
                   check=True, capture_output=True, cwd=ROOT)
    for c in (["init", "-q", "-b", "main"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *c], cwd=ws, check=True)
    (ws / "data").mkdir()
    (ws / "data" / "test.csv").write_text("x\n1\n")
    (ws / "method" / "run.py").write_text(RUN.format(x=1))
    tpl = tmp_path / "run_template.py"
    tpl.write_text(RUN)
    subprocess.run(["git", "add", "-A"], cwd=ws, check=True)
    subprocess.run(["git", "commit", "-qm", "setup"], cwd=ws, check=True)
    exe = fake_cli(tmp_path, FAKE.replace('TEMPLATE_PATH', str(tpl)))
    backends.protect(security.protected_paths(data))
    yield exe, ws, tmp_path
    backends.protect(security.protected_paths(ROOT / "data"))


def test_claude_swarm_three_stages(setup, monkeypatch):
    exe, ws, tmp = setup
    # every measured process tree (each session, each verifier call) reports 1 CPU-second: the study's total must be
    # exactly the number of them, stage A counted once
    measured = []

    class OneSecond:
        def __init__(self, *a, **k):
            measured.append(1)

        def stop(self):
            return {"cpu_seconds": 1.0}
    monkeypatch.setattr(backends.usage, "Meter", OneSecond)
    events, asked = [], [[{"node": "n0", "action": "follow", "text": "set X to 5"}]]
    ctx = RunContext(project_id="p1", seed="s", brief={}, workspace=ws, python=sys.executable, brand="Stemma",
                     emit=lambda kind, msg, phase=None: events.append((kind, msg)), transcript=tmp / "logs" / "p1.agent.jsonl",
                     swarm=True, swarm_parallel=2, swarm_rounds=6, steering=lambda: asked.pop() if asked else [])
    out = ClaudeBackend(str(exe), "opus").run(ctx)
    assert out["status"] == "done" and out["summary"] == "paper written"
    st = engine.load(ProjectPaths(ws))
    assert st["frozen"] and st["frozen"]["score"] == 1.0          # the steered agent found X = 5 (loss 1)
    rounds = [n for n in st["nodes"] if n["round"]]
    steered_ids = {a["id"] for a in st["agents"] if engine.steered(a)}
    assert len(rounds) >= 6 and all(n["change"].startswith("X to") for n in rounds if n.get("ok") and n["agent"] not in steered_ids)
    # a steered agent's own descriptions stay private: swarm.json, the registry, the commits and SWARM.md carry a placeholder
    mine = [n for n in rounds if n["agent"] in steered_ids]
    assert mine and all(n["change"] == engine.STEERED_CHANGE for n in mine)
    priv = json.loads((ws / "results" / engine.PRIVATE).read_text())
    assert any(k.startswith("change:") for k in priv)
    assert "X = 5" in (ws / "method" / "run.py").read_text()        # the champion is in the study
    meters = [json.loads(m)["model_usd"] for k, m in events if k == "meter"]
    # every session costs the same here (same token counts): stage A + every round + stage C, added up, not overwritten
    one = meters[0]
    assert max(meters) == pytest.approx(one * (2 + len(rounds)), rel=0.02)
    assert any(k == "swarm" for k, _ in events)
    # CPU: stage A once, every round, every verifier run; never stage A twice
    assert ctx.usage.get("cpu_seconds") == pytest.approx(float(len(measured)))
    calls = [json.loads(x) for x in (tmp / "calls.jsonl").read_text().splitlines()]
    round_calls = [c for c in calls if "SWARM_CHANGE" in c["tail"] or "SWARM_CHANGE" in c["prompt"]]
    assert len(round_calls) >= 6
