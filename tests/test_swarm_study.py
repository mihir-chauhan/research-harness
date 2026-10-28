"""A study run as a swarm on the site (RH_SWARM=on, the demo agent): the live state reaches the page, the owner's
direction on a node is taken, the champion is frozen before the main runs, and the paper has its exploration."""
import json
import time
from pathlib import Path

from conftest import confirmed, sign_in, wait_for
from test_platform import start_project, to_approval


def test_swarm_study_end_to_end(make_client):
    client = make_client(swarm="on", swarm_rounds=8, swarm_parallel=2)
    sign_in(client)
    pid = start_project(client)
    to_approval(client, pid)
    single = client.get(f"/api/projects/{pid}").json()
    levels = {lv["key"]: lv for lv in single["explore"]["levels"]}
    assert single["explore"]["level"] == "single" and all(lv["available"] for lv in levels.values())
    assert levels["single"]["credits"] < levels["focused"]["credits"] < levels["balanced"]["credits"] < levels["wide"]["credits"]
    r = client.post(f"/api/projects/{pid}/explore", json={"level": "wide"})
    assert r.status_code == 200 and r.json()["credits"] == levels["wide"]["credits"]
    assert client.get(f"/api/projects/{pid}").json()["confirm"]["credits"] == levels["wide"]["credits"]     # what is confirmed and held
    assert client.post(f"/api/projects/{pid}/start", json=confirmed(client, pid)).status_code == 200
    # wait until the swarm has a scored round, then steer at the best node
    end, sw = time.time() + 240, {}
    while time.time() < end:
        sw = client.get(f"/api/projects/{pid}/swarm").json()
        if any(n.get("state") == "done" and n.get("round") for n in sw.get("nodes", [])):
            break
        time.sleep(0.3)
    assert sw["agents"] and sw["meta"]["metric"] == "steps_to_tol"
    target = sw["meta"]["summary"]["best_node"] or "n0"
    r = client.post(f"/api/projects/{pid}/swarm/steer", json={"node": target, "action": "follow", "text": "try beta = 0.85"})
    assert r.status_code == 200, r.text
    st = wait_for(client, pid, ("done", "failed"))
    assert st["status"] == "done", st.get("error")
    sw = client.get(f"/api/projects/{pid}/swarm").json()
    assert sw["meta"]["frozen"] and sw["meta"]["champion"]
    assert len([n for n in sw["nodes"] if n["round"]]) >= 8
    assert any(a.get("steered") for a in sw["agents"])            # the owner's direction became an agent
    assert all(s["taken"] for s in sw["steer"])
    ws = Path(client.app_ref.state.db.project(pid)["workspace"]) if hasattr(client.app_ref.state, "db") else None
    rows = client.get(f"/api/projects/{pid}").json()
    assert any("Swarm" in e["message"] for e in rows["events"])
    # the swarm did better than the method it started from, on the validation seeds
    meta = sw["meta"]["summary"]
    print(json.dumps([(n["id"], n.get("agent"), n.get("bias"), n.get("score"), n.get("kept"), n.get("note"), n.get("change")) for n in sw["nodes"]], indent=0))
    assert meta["best"] < meta["baseline"] and meta["gain"] > 0
    # ---- publish: the paper page carries the swarm, the media, and a fork button
    r = client.post(f"/api/projects/{pid}/publish", json={})
    assert r.status_code == 200, r.text
    paper_id = r.json()["paper_id"]
    page = client.get(f"/papers/{paper_id}")
    assert page.status_code == 200 and "Fork paper" in page.text and "swarm-graph" in page.text
    tree = client.get(f"/papers/{paper_id}/swarm.json").json()
    assert len(tree["nodes"]) == len(sw["nodes"]) and not any(isinstance(a.get("steered"), dict) for a in tree["agents"])
    traj = client.get(f"/papers/{paper_id}/media/trajectories.json")
    assert traj.status_code == 200 and traj.json()["kind"] == "trajectory" and traj.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/papers/{paper_id}/media/..%2Fpaper.pdf").status_code == 404
    # ---- fork it: a new study that starts from this paper, linked once it is published
    r = client.post(f"/api/papers/{paper_id}/fork", json={"direction": "Test whether Nesterov momentum keeps the gain at condition number 10"})
    assert r.status_code == 200, r.text
    fork_pid = r.json()["id"]
    fork = client.get(f"/api/projects/{fork_pid}").json()
    assert paper_id in fork["seed"] and "fork" in fork["seed"]
    assert client.get(f"/papers/{paper_id}").text.count("in progress") >= 1      # one fork in progress shows on the page
    # ---- the graph and the author's page
    g = client.get("/api/v1/graph").json()
    assert any(n["id"] == paper_id and n["handle"] for n in g["nodes"])
    me = client.get("/me", follow_redirects=True)
    assert me.status_code == 200 and "S-index" in me.text and paper_id in me.text
