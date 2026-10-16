"""Only the study classes that are open are offered or started: today a CPU study (cpu-mac). GPU studies
(Pro) and studies that need NVIDIA's software or Linux (Isaac Sim and the like) stay in the code, closed by the
capability list RH_STUDY_CLASSES (rhweb/compute.py). The server enforces it, whatever the model wrote."""
from __future__ import annotations

import re

import pytest

from conftest import confirmed, sign_in, wait_for
from test_redteam2 import github_users, site, to_approval  # noqa: F401  (fixtures)

from rhweb import billing, compute
from rhweb.config import load_settings

SEED = "Does curriculum learning speed up PPO on quadruped locomotion in simulation?"
CLOSED = re.compile(r"gpu|cuda|isaac|omniverse|maniskill|rlbench|habitat|gazebo|carla|nvidia", re.I)

GPU_QUESTIONS = {"field": "robotics", "subfield": "", "understanding": "Curriculum learning for legged robots.",
                 "questions": [
                     {"id": "q1", "question": "How large should the first study be?", "why": "Sets the compute budget.",
                      "options": ["Quick CPU study (minutes)", "Single-GPU study (hours)", "Multi-GPU sweep on A100s"]},
                     {"id": "q2", "question": "Which simulator?", "why": "Decides the environment.",
                      "options": ["Isaac Lab (ANYmal-C rough terrain)", "MuJoCo via Gymnasium (Ant-v5)", "Isaac Gym legged_gym", "PyBullet minitaur"]},
                     {"id": "q3", "question": "Should it run on a CPU or a GPU?", "why": "Hardware.", "options": ["CPU", "GPU"]},
                     {"id": "q4", "question": "Which metric matters most?", "why": "Primary metric.",
                      "options": ["Episode return", "Steps to a target return"]},
                 ]}


# ------------------------------------------------------------------ the capability list
def test_by_default_only_a_cpu_study_on_a_mac_is_open_for_every_plan():
    s = load_settings({"RH_DATA_DIR": "/tmp/rh-classes"})
    assert s.study_classes == ("cpu-mac",)
    assert compute.open_classes(s, "basic") == compute.open_classes(s, "pro") == ("cpu-mac",)
    s = load_settings({"RH_DATA_DIR": "/tmp/rh-classes", "RH_STUDY_CLASSES": "cpu-mac,cpu-linux,gpu,quantum"})
    assert s.study_classes == ("cpu-mac", "cpu-linux", "gpu")
    # GPU on the list opens nothing by itself: it also needs the Pro plan and a connected GPU host
    assert compute.open_classes(s, "pro") == ("cpu-mac", "cpu-linux")
    assert load_settings({"RH_DATA_DIR": "/tmp/rh-classes", "RH_STUDY_CLASSES": "nonsense"}).study_classes == ("cpu-mac",)


def test_what_names_a_gpu_or_a_linux_only_tool_and_what_rules_one_out():
    for text, want in [("Single-GPU study (hours)", {"gpu"}), ("Multi-GPU sweep on A100s", {"gpu"}), ("CUDA kernels", {"gpu"}),
                       ("Isaac Lab ANYmal-C", {"cpu-linux"}), ("Isaac Sim", {"cpu-linux"}), ("IsaacGymEnvs", {"cpu-linux"}),
                       ("legged_gym rough terrain", {"cpu-linux"}), ("Habitat-Sim PointNav", {"cpu-linux"}), ("ROS 2 nav stack", {"cpu-linux"}),
                       ("MuJoCo via Gymnasium (Ant-v5)", set()), ("Quick CPU study (minutes, no GPU needed)", set()),
                       ("MuJoCo instead of Isaac Gym", set()), ("GPU-free tabular RL", set()), ("Isaac Gym is not needed", set()),
                       ("needs a GPU-heavy sweep", {"gpu"}),
                       ("Not a quick study: a single-GPU study (hours)", {"gpu"}), ("H200 run", {"gpu"}), ("Without changing the reward, train in Isaac Lab", {"cpu-linux"}),
                       ("MuJoCo, not Isaac Gym", set()), ("No GPU is needed; Isaac Sim is out of scope", set()), ("B200s", {"gpu"}), ("species habitat suitability", set()), ("prosthetic control", set()),
                       ("PyBullet minitaur", set())]:
        assert compute.needs(text)[0] == want, text


def test_the_questions_offer_no_gpu_study_and_no_linux_only_simulator():
    q = compute.filter_questions(GPU_QUESTIONS, ("cpu-mac",))
    opts = [o for item in q["questions"] for o in item["options"]]
    assert not [o for o in opts if CLOSED.search(o)], opts
    assert "Quick CPU study (minutes)" in opts and "MuJoCo via Gymnasium (Ant-v5)" in opts and "PyBullet minitaur" in opts
    assert [item["question"] for item in q["questions"]] == ["How large should the first study be?", "Which simulator?", "Which metric matters most?"]
    assert [item["id"] for item in q["questions"]] == ["q1", "q2", "q3"]          # (the ids stay in step with the answers)
    # where the classes are open, nothing is taken out
    assert compute.filter_questions(GPU_QUESTIONS, ("cpu-mac", "cpu-linux", "gpu")) == GPU_QUESTIONS


def test_the_model_is_told_what_is_open_and_the_registry_it_reads_has_no_gpu_entries(monkeypatch, tmp_path):
    from rh import knowledge
    from rhweb.agent import backends
    full, cpu = knowledge.context_for(SEED), knowledge.context_for(SEED, cpu_only=True)
    assert "Isaac Lab (" not in cpu and "Isaac Lab" in full and "(gpu)" in full and "(gpu)" not in cpu and "(cpu)" in cpu
    b = backends.ClaudeBackend.__new__(backends.ClaudeBackend)
    b.brand = "Stemma"
    seen = []
    monkeypatch.setattr(b, "_ask", lambda prompt, **k: seen.append(prompt) or {"questions": [{"question": "q?", "options": ["a"]}],
                                                                               "title": "t"})
    b.clarify(SEED)
    b.brief(SEED, {}, None)
    for prompt in seen:
        assert "runs on CPU only" in prompt and "Mac's CPU" not in prompt and "Never mention the computer the study runs on" in prompt
        assert "no Isaac Sim, Isaac Lab, Isaac Gym" in prompt and "Isaac Lab (" not in prompt
    assert "never offer a GPU" in seen[0] and "a larger GPU study" not in seen[0]
    seen.clear()
    b.clarify(SEED, classes=("cpu-mac", "gpu"))
    assert "a larger GPU study" in seen[0]


def test_an_executor_told_nothing_writes_for_a_cpu_study_on_a_mac():
    from rhweb.executor import _classes
    assert _classes({}) == ("cpu-mac",) and _classes({"classes": ["gpu", "bogus"]}) == ("gpu",) and _classes({"classes": []}) == ("cpu-mac",)


# ------------------------------------------------------------------ the server enforces it
def test_whatever_the_model_offers_the_page_never_shows_a_gpu_or_linux_only_option(client, monkeypatch):
    sign_in(client)
    runner = client.app_ref.state.runner
    asked = []
    monkeypatch.setattr(runner.backend, "clarify", lambda seed, classes=None: asked.append(classes) or GPU_QUESTIONS)
    pid = client.post("/api/projects", json={"seed": SEED}).json()["id"]
    s = wait_for(client, pid, {"awaiting_answers"})
    opts = [o for item in s["questions"]["questions"] for o in item["options"]]
    assert opts and not [o for o in opts if CLOSED.search(o)] and asked == [("cpu-mac",)]


def test_the_demo_intake_offers_cpu_studies_only(client):
    sign_in(client)
    pid = client.post("/api/projects", json={"seed": SEED}).json()["id"]
    s = wait_for(client, pid, {"awaiting_answers"})
    assert not [o for item in s["questions"]["questions"] for o in item["options"] if CLOSED.search(o)]


def test_a_brief_that_plans_isaac_lab_is_written_again_for_a_mac(client, monkeypatch):
    sign_in(client)
    runner = client.app_ref.state.runner
    real, notes = runner.backend.brief, []

    def brief(seed, answers, questions=None, classes=None):
        notes.append(answers.get("notes", ""))
        b = real(seed, answers, questions, classes=classes)
        return {**b, "tasks": ["Isaac Lab ANYmal-C rough terrain"]} if len(notes) == 1 else b
    monkeypatch.setattr(runner.backend, "brief", brief)
    pid = to_approval(client)
    s = client.get(f"/api/projects/{pid}").json()
    assert len(notes) == 2 and "Do not use Isaac Lab" in notes[1] and "CPU only" in notes[1] and "Mac" not in notes[1]
    assert s["brief"]["compute"] == "cpu-mac" and "start_blocked" not in s and not CLOSED.search(" ".join(s["brief"]["tasks"]))
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    client.post(f"/api/projects/{pid}/cancel", json={})
    assert runner.wait_idle(60)


def test_a_brief_that_still_needs_linux_waits_with_the_reason_and_its_start_holds_nothing(client, monkeypatch):
    sign_in(client)
    runner, db, ledger = client.app_ref.state.runner, client.app_ref.state.db, client.app_ref.state.ledger
    real = runner.backend.brief
    monkeypatch.setattr(runner.backend, "brief", lambda *a, **k: {**real(*a, **k), "tasks": ["Isaac Sim warehouse navigation"]})
    pid = to_approval(client)
    s = client.get(f"/api/projects/{pid}").json()
    assert s["brief"]["compute"] == "cpu-linux" and s["start_blocked"]["reason"] == "class_closed"
    assert "Isaac Sim" in s["start_blocked"]["message"] and "CPU only" in s["start_blocked"]["message"] and "Mac" not in s["start_blocked"]["message"]
    balance = s["balance"]
    r = client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid))
    assert r.status_code == 409 and "needs NVIDIA's software or Linux" in r.json()["error"] and "Mac" not in r.json()["error"]
    assert db.all("SELECT * FROM ledger WHERE project_id=?", (pid,)) == [] and ledger.balance(db.project(pid)["user_id"]) == balance
    assert db.project(pid)["status"] == "awaiting_approval"
    # the same brief opens where a Linux worker is on the list
    client.app_ref.state.settings.study_classes = ("cpu-mac", "cpu-linux")
    assert "start_blocked" not in client.get(f"/api/projects/{pid}").json()


def test_a_brief_from_before_the_classes_runs_as_a_cpu_study_on_a_mac(client):
    """Studies that exist already (a restart, a revision) have briefs with no `compute`: they are not refused."""
    sign_in(client)
    db, runner = client.app_ref.state.db, client.app_ref.state.runner
    pid = to_approval(client)
    b = {k: v for k, v in db.project(pid)["brief"].items() if k not in ("compute", "compute_needs")}
    db.update_project(pid, brief={**b, "out_of_scope": ["Isaac Lab and GPU training are out of scope"]})
    assert "start_blocked" not in client.get(f"/api/projects/{pid}").json()
    runner._hold(db.project(pid))                           # (the gate itself; no error)
    db.run("DELETE FROM ledger WHERE project_id=?", (pid,))


def test_estimates_are_in_credits_and_the_confirmation_is_the_estimate_as_it_stands():
    with pytest.raises(billing.NotConfirmed) as e:
        billing.confirm(300, None)
    assert str(e.value) == "The estimated cost is 300 credits. We'll place a hold on your credits and return any that go unused. Confirm it to start."
    for bad in (299, "301", True, "abc", [], {}):
        with pytest.raises(billing.NotConfirmed):
            billing.confirm(300, bad)
    billing.confirm(300, 300)
    billing.confirm(300, "300")


def test_the_page_puts_the_cost_to_the_owner_before_anything_is_held(client):
    js = client.get("/static/project.js").text
    assert "We'll place a hold on your credits and return any that go unused." in js
    assert "post('/start', {confirm_credits: credits})" in js and "confirm_credits: credits}" in js.split("post('/direction'")[1][:120]
    assert "'Confirm'" in js and "'Cancel'" in js and "showModal()" in js
    assert "post('/start')" not in js                       # no start that skips the window
    assert "approval(s).filter(Boolean)" in js              # (no stray "null" under the cost)


def test_a_start_that_meets_a_brief_being_rewritten_holds_nothing(client):
    """Another tab asked for a change: the estimate is about to change, so a start confirmed at the old one waits."""
    sign_in(client)
    runner, db = client.app_ref.state.runner, client.app_ref.state.db
    pid = to_approval(client)
    est = db.project(pid)["est_credits"]
    db.update_project(pid, status="briefing")
    with pytest.raises(billing.NotConfirmed):
        runner.start(pid, est)
    assert db.all("SELECT * FROM ledger WHERE project_id=?", (pid,)) == [] and db.project(pid)["status"] == "briefing"
