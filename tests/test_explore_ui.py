"""The Exploration panel of a study page: the tab and panel are there, its scripts and stylesheet are served from the
site (the CSP allows nothing else), and the scripts never put server text into the page as markup."""
import re
from pathlib import Path

from conftest import sign_in, wait_for

STATIC = Path(__file__).resolve().parents[1] / "rhweb" / "static"


def test_without_the_swarm_the_study_page_has_no_exploration_tab(client):
    sign_in(client)
    r = client.post("/api/projects", json={"seed": "Does heavy-ball momentum help on badly conditioned least squares problems?"})
    pid = r.json()["id"]
    html = client.get(f"/p/{pid}").text
    assert 'id="tab-exploration"' not in html and 'id="panel-exploration"' not in html and "/static/explore.js" not in html


def test_study_page_has_the_exploration_tab_and_its_scripts(make_client):
    client = make_client(swarm="on")
    sign_in(client)
    r = client.post("/api/projects", json={"seed": "Does heavy-ball momentum help on badly conditioned least squares problems?"})
    pid = r.json()["id"]
    wait_for(client, pid, {"awaiting_answers"})
    html = client.get(f"/p/{pid}").text
    assert re.search(r'role="tab" id="tab-exploration" data-tab="exploration" aria-controls="panel-exploration" aria-selected="false"', html)
    panel = html[html.index('id="panel-exploration"'):html.index('id="panel-results"')]
    assert 'role="tabpanel" aria-labelledby="tab-exploration"' in panel and f'id="explore" data-pid="{pid}"' in panel
    assert 'data-level="single"' in panel                          # the empty state says a single pass runs no swarm
    assert 'style="' not in panel                                   # the CSP blocks inline styles
    for src in ("swarmgraph.js", "explore.js"):
        assert f'<script src="/static/{src}?v=' in html
        assert client.get(f"/static/{src}").status_code == 200
    assert '<link rel="stylesheet" href="/static/explore.css?v=' in html
    assert html.index("/static/swarmgraph.js") < html.index("/static/explore.js")
    # the swarm endpoint the panel polls: nothing yet before the run
    st = client.get(f"/api/projects/{pid}/swarm").json()
    assert st["meta"] is None and st["can_steer"] is False and isinstance(st["media"], list)


def test_exploration_scripts_insert_text_not_markup():
    for name in ("swarmgraph.js", "explore.js"):
        js = (STATIC / name).read_text()
        assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js, name
    assert "window.SwarmGraph = {mount" in (STATIC / "swarmgraph.js").read_text()
