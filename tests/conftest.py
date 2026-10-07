"""Shared fixtures: a platform app wired to the mock agent, a fake GitHub and a fake citation
resolver, so the suite runs offline and creates nothing outside tmp_path."""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

KNOWN_ARXIV = {
    "1412.6980": {"title": "Adam: A Method for Stochastic Optimization", "authors": ["Diederik P. Kingma", "Jimmy Ba"], "year": 2014,
                  "url": "https://arxiv.org/abs/1412.6980", "arxiv": "1412.6980"},
    "1609.04747": {"title": "An overview of gradient descent optimization algorithms", "authors": ["Sebastian Ruder"], "year": 2016,
                   "url": "https://arxiv.org/abs/1609.04747", "arxiv": "1609.04747"},
    "1706.03762": {"title": "Attention Is All You Need", "authors": ["Ashish Vaswani", "Noam Shazeer"], "year": 2017,
                   "url": "https://arxiv.org/abs/1706.03762", "arxiv": "1706.03762"},
}
KNOWN_DOI = {
    "10.1016/0041-5553(64)90137-5": {"title": "Some methods of speeding up the convergence of iteration methods", "authors": ["B.T. Polyak"],
                                     "year": 1964, "doi": "10.1016/0041-5553(64)90137-5", "url": "https://doi.org/10.1016/0041-5553(64)90137-5"},
}


class FakeResolver:
    """Stands in for arXiv / Crossref / OpenAlex."""

    def __init__(self, arxiv=None, doi=None, search=None):
        self.arxiv, self.doi, self.search = dict(KNOWN_ARXIV if arxiv is None else arxiv), dict(KNOWN_DOI if doi is None else doi), search or []
        self.calls = 0

    def arxiv_lookup(self, ids):
        self.calls += 1
        return {i: self.arxiv[i] for i in ids if i in self.arxiv}

    def crossref_doi(self, doi):
        self.calls += 1
        return self.doi.get(doi)

    def crossref_search(self, title, author=""):
        return list(self.search)

    def openalex_search(self, title):
        return []

    def arxiv_title_search(self, title):
        return []


PRIOR_WORK = [      # what the fake literature search returns: real papers, abstracts shortened
    {"source": "arxiv", "id": "1412.6980", "title": "Adam: A Method for Stochastic Optimization", "authors": ["Diederik P. Kingma", "Jimmy Ba"],
     "year": 2014, "venue": "arXiv", "url": "https://arxiv.org/abs/1412.6980",
     "abstract": "We introduce Adam, an algorithm for first-order gradient-based optimization of stochastic objective functions, based on "
                 "adaptive estimates of lower-order moments. Empirical results demonstrate that Adam works well in practice and compares "
                 "favorably to other stochastic optimization methods."},
    {"source": "s2", "id": "s2-ruder", "arxiv": "1609.04747", "title": "An overview of gradient descent optimization algorithms",
     "authors": ["Sebastian Ruder"], "year": 2016, "venue": "arXiv", "url": "https://www.semanticscholar.org/paper/x",
     "abstract": "Gradient descent optimization algorithms, while increasingly popular, are often used as black-box optimizers. This article "
                 "aims to provide the reader with intuitions with regard to the behaviour of different algorithms."},
    {"source": "openalex", "id": "https://openalex.org/W1", "doi": "10.1016/0041-5553(64)90137-5",
     "title": "Some methods of speeding up the convergence of iteration methods", "authors": ["B.T. Polyak"], "year": 1964,
     "venue": "USSR Computational Mathematics and Mathematical Physics", "url": "https://doi.org/10.1016/0041-5553(64)90137-5",
     "abstract": "For the solution of the functional equation P(x) = 0 (where P is an operator, usually linear, from B into B, and B is a "
                 "Banach space) iteration methods are generally used."},
]


class FakeSearch:
    """Stands in for arXiv / Semantic Scholar / OpenAlex / OpenReview in the novelty gate. `papers` is what every
    query returns; `answered` and `failed` say which indexes replied."""

    def __init__(self, papers=None, answered=("arxiv", "s2", "openalex", "openreview"), failed=None):
        self.papers, self.answered, self.failed = list(PRIOR_WORK if papers is None else papers), list(answered), dict(failed or {})
        self.queries = []

    def __call__(self, query, limit=12):
        self.queries.append(query)
        return {"papers": [dict(p) for p in self.papers], "answered": list(self.answered), "failed": dict(self.failed)}


class FakeGitHub:
    def __init__(self):
        self.created, self.pushed, self.visibility = [], [], {}

    def create_repo(self, name, description="", private=True):
        self.created.append(name)
        self.visibility[f"tester/{name}"] = private
        return {"full_name": f"tester/{name}", "html_url": f"https://github.com/tester/{name}", "clone_url": f"https://github.com/tester/{name}.git"}

    def push(self, workspace, clone_url, branch="main"):
        self.pushed.append(clone_url)

    def mirror(self, workspace, clone_url, expected=None, branch="main"):
        self.push(workspace, clone_url, branch)
        return {"sha": None, "pushed": True, "tampered": False, "rejected": None, "moved_back": None, "restored": False, "other_branches": []}

    def set_private(self, full_name, private):
        self.visibility[full_name] = private


@pytest.fixture(autouse=True)
def _own_cache_dir(tmp_path, monkeypatch):
    """Pacing lock files and the arXiv record cache stay inside the test's tmp_path."""
    monkeypatch.setenv("RH_CACHE_DIR", str(tmp_path / "rh-cache"))


@pytest.fixture(autouse=True)
def _no_live_literature_search(monkeypatch):
    """An app built without a searcher would query the real indexes: in the suite it gets the fake one."""
    from rhweb import gates
    fake = FakeSearch()
    monkeypatch.setattr(gates.ScholarSearch, "__call__", lambda self, query, limit=12: fake(query, limit))


@pytest.fixture
def resolver():
    return FakeResolver()


@pytest.fixture
def fake_github():
    return FakeGitHub()


@pytest.fixture
def searcher():
    return FakeSearch()


@pytest.fixture
def settings(tmp_path):
    from rhweb.config import load_settings
    return load_settings({"RH_DATA_DIR": str(tmp_path / "data"), "RH_AGENT": "mock", "RH_DEV_CODE": "test-code-1234",
                          "RH_SHOW_DEMO": "1", "RH_SIGNUP_CREDITS": "500", "RH_RATE_READ": "0", "RH_RATE_WRITE": "0",   # the suite polls fast; the limits have their own test
                          "RH_MIN_PAGES": "1"})         # the demo study's paper is two pages; the real minimum (4) has its own test


@pytest.fixture
def make_client(settings, resolver, fake_github, searcher):
    from fastapi.testclient import TestClient

    from rhweb.app import create_app

    def make(login="tester", name="Test Researcher", **overrides):
        for k, v in overrides.items():
            setattr(settings, k, v)
        app = create_app(settings, github_for=lambda u: fake_github, resolver=resolver, dev_identity={"login": login, "name": name},
                         searcher=searcher)
        c = TestClient(app, base_url="http://testserver")
        c.app_ref = app
        return c
    return make


@pytest.fixture
def client(make_client):
    return make_client()


def sign_in(client, code="test-code-1234"):
    return client.post("/auth/dev", data={"code": code}, follow_redirects=False)


def wait_for(client, pid, statuses, timeout=240):
    end = time.time() + timeout
    state = None
    while time.time() < end:
        state = client.get(f"/api/projects/{pid}").json()
        if state["status"] in statuses:
            return state
        time.sleep(0.2)
    raise AssertionError(f"project stuck in {state and state['status']}: {state and state.get('error')}")


needs_tex = pytest.mark.skipif(shutil.which("tectonic") is None and shutil.which("latexmk") is None, reason="no LaTeX engine")
