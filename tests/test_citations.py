import time

from rh import citations

from conftest import FakeResolver

BIB = r"""
@article{kingma2014adam, title={{Adam: A Method for Stochastic Optimization}}, author={Diederik P. Kingma and Jimmy Ba},
  journal={arXiv preprint arXiv:1412.6980}, year={2014}, eprint={1412.6980}, archivePrefix={arXiv}}
@article{polyak1964some, title={Some methods of speeding up the convergence of iteration methods}, author={Polyak, B. T.},
  year={1964}, doi={10.1016/0041-5553(64)90137-5}}
@inproceedings{fake2023magic, title={A Magical Method That Solves Everything}, author={Nobody, A.}, booktitle={NeurIPS}, year={2023}}
@article{wrong2017id, title={Diffusion Models Beat GANs on Image Synthesis}, author={Dhariwal, P.}, journal={ArXiv}, volume={abs/1706.03762}, year={2021}}
@article{s2style, title={An overview of gradient descent optimization algorithms}, author={Sebastian Ruder}, journal={ArXiv}, volume={abs/1609.04747}, year={2016}}
"""


def test_parse_bib_and_ids():
    entries = {e["key"]: e for e in citations.parse_bib(BIB)}
    assert set(entries) == {"kingma2014adam", "polyak1964some", "fake2023magic", "wrong2017id", "s2style"}
    assert citations.ids_of(entries["kingma2014adam"]) == ("1412.6980", None)
    assert citations.ids_of(entries["polyak1964some"]) == (None, "10.1016/0041-5553(64)90137-5")
    assert citations.ids_of(entries["s2style"])[0] == "1609.04747"      # id hidden in a Semantic Scholar style volume field
    assert citations.ids_of(entries["fake2023magic"]) == (None, None)
    assert entries["kingma2014adam"]["fields"]["title"] == "{Adam: A Method for Stochastic Optimization}"


def test_arxiv_doi_is_treated_as_arxiv_id():
    e = citations.parse_bib("@misc{x, title={T}, doi={10.48550/arXiv.1412.6980}}")[0]
    assert citations.ids_of(e) == ("1412.6980", None)


def test_verify_statuses():
    res = {r["key"]: r for r in citations.verify_entries(citations.parse_bib(BIB), FakeResolver())}
    assert res["kingma2014adam"]["status"] == "verified" and res["kingma2014adam"]["method"] == "arxiv-id"
    assert res["polyak1964some"]["status"] == "verified" and res["polyak1964some"]["method"] == "doi"
    assert res["s2style"]["status"] == "verified"
    assert res["fake2023magic"]["status"] == "not_found"                 # no index knows it
    assert res["wrong2017id"]["status"] == "mismatch"                    # real id, different paper
    assert "Attention" in res["wrong2017id"]["note"]


def test_title_search_needs_author_and_year():
    hit = {"title": "A Magical Method That Solves Everything", "authors": ["Someone Else"], "year": 2023, "url": "https://doi.org/10.1/x"}
    e = [x for x in citations.parse_bib(BIB) if x["key"] == "fake2023magic"]
    assert citations.verify_entries(e, FakeResolver(search=[hit]))[0]["status"] == "not_found"      # first author differs
    hit["authors"] = ["A. Nobody"]
    assert citations.verify_entries(e, FakeResolver(search=[hit]))[0]["status"] == "verified"
    hit["year"] = 2019
    assert citations.verify_entries(e, FakeResolver(search=[hit]))[0]["status"] == "not_found"      # wrong year


def test_network_failure_is_not_verified():
    class Down(FakeResolver):
        def arxiv_lookup(self, ids):
            raise RuntimeError("503 from arXiv")
    e = [x for x in citations.parse_bib(BIB) if x["key"] == "kingma2014adam"]
    assert citations.verify_entries(e, Down())[0]["status"] == "error"


def test_verify_paper_report_and_staleness(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    (paper / "refs.bib").write_text(BIB)
    (paper / "sections" / "intro.tex").write_text(r"We use Adam~\cite{kingma2014adam} and momentum~\cite{polyak1964some}. % \cite{fake2023magic}")
    rep = citations.verify_paper(paper, FakeResolver())
    assert rep["summary"]["ok"] and rep["summary"]["cited"] == 2 and rep["summary"]["cited_verified"] == 2
    assert citations.report_is_current(paper, citations.load_report(paper))[0]
    # citing an unverifiable entry breaks it
    (paper / "sections" / "intro.tex").write_text(r"\cite{kingma2014adam,fake2023magic}")
    rep = citations.verify_paper(paper, FakeResolver())
    assert not rep["summary"]["ok"] and rep["summary"]["unverified_cited"] == ["fake2023magic"]
    # editing a verified entry after the check makes the report stale
    (paper / "sections" / "intro.tex").write_text(r"\cite{kingma2014adam}")
    citations.verify_paper(paper, FakeResolver())
    (paper / "refs.bib").write_text(BIB.replace("Adam: A Method for Stochastic Optimization", "Adam Is All You Need"))
    ok, why = citations.report_is_current(paper, citations.load_report(paper))
    assert not ok and "kingma2014adam" in why
    # a cite key that is not in the bib at all
    (paper / "sections" / "intro.tex").write_text(r"\cite{ghost2020}")
    assert citations.verify_paper(paper, FakeResolver())["summary"]["cited_but_missing_from_bib"] == ["ghost2020"]


def test_verified_entries_are_cached(tmp_path):
    paper = tmp_path / "paper"
    (paper / "sections").mkdir(parents=True)
    (paper / "refs.bib").write_text(BIB)
    (paper / "sections" / "a.tex").write_text(r"\cite{kingma2014adam}")
    r = FakeResolver()
    citations.verify_paper(paper, r)
    first = r.calls
    citations.verify_paper(paper, r)
    assert r.calls - first < first      # verified entries are not looked up again


# --------------------------------------------------------------------------- shared pacing and the arXiv cache
def test_requests_to_one_host_are_paced_across_callers(monkeypatch):
    from rh import netpace
    monkeypatch.setitem(netpace.MIN_INTERVAL, "export.arxiv.org", 0.3)
    t0 = time.time()
    assert netpace.pace("https://export.arxiv.org/api/query") == 0.0          # first caller goes at once
    waited = netpace.pace("https://export.arxiv.org/api/query?id_list=1")      # second waits its turn
    assert 0.2 <= waited <= 0.3 and time.time() - t0 >= 0.28
    assert netpace.pace("https://example.org/anything") == 0.0                 # hosts without a limit are not delayed


def test_arxiv_lookup_uses_cached_records_and_fetches_only_the_rest(monkeypatch):
    from rh import citations, netpace
    asked = []

    class R:
        status_code = 200
        text = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1706.03762v7</id>'
                "<title>Attention Is All\n You Need</title><published>2017-06-12T00:00:00Z</published>"
                "<author><name>Ashish Vaswani</name></author></entry></feed>")

        def raise_for_status(self):
            pass

    def fake_get(url, params=None, **kw):
        asked.append(params["id_list"])
        return R()

    monkeypatch.setattr(citations, "_get", fake_get)
    first = citations.arxiv_lookup(["1706.03762"])
    assert first["1706.03762"]["title"] == "Attention Is All You Need" and asked == ["1706.03762"]
    again = citations.arxiv_lookup(["1706.03762", "9999.00001"])              # the known id comes from disk
    assert again["1706.03762"] == first["1706.03762"] and asked == ["1706.03762", "9999.00001"]
    assert "9999.00001" not in again                                           # an id the API does not return is never invented
    assert netpace.arxiv_cached("9999.00001") is None
    monkeypatch.setenv("RH_NO_CACHE", "1")
    citations.arxiv_lookup(["1706.03762"])
    assert asked[-1] == "1706.03762"                                           # cache off: asked again


def test_arxiv_lookup_falls_back_to_the_doi_registry_when_the_api_is_rate_limited(monkeypatch):
    import requests

    from rh import citations
    monkeypatch.setenv("RH_NO_CACHE", "1")
    asked = []

    class DataCite:
        def __init__(self, status, body=None):
            self.status_code, self._body = status, body or {}

        def json(self):
            return self._body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

    def fake_get(url, params=None, **kw):
        asked.append(url)
        if "export.arxiv.org" in url:
            raise requests.HTTPError("429 from https://export.arxiv.org/api/query")
        if url.endswith("arXiv.1706.03762"):
            return DataCite(200, {"data": {"attributes": {"titles": [{"title": "Attention Is All You Need"}], "publicationYear": 2017,
                                                          "creators": [{"name": "Vaswani, Ashish"}, {"name": "Shazeer, Noam"}]}}})
        return DataCite(404)

    monkeypatch.setattr(citations, "_get", fake_get)
    got = citations.arxiv_lookup(["1706.03762", "3101.99999"])
    assert got["1706.03762"]["title"] == "Attention Is All You Need" and got["1706.03762"]["authors"][0] == "Ashish Vaswani"
    assert got["1706.03762"]["year"] == 2017 and got["1706.03762"]["source"] == "datacite"
    assert "3101.99999" not in got                      # no DOI record: the id does not exist, and nothing is invented
    assert sum("datacite" in u for u in asked) == 2

    def all_down(url, params=None, **kw):
        raise requests.ConnectionError("offline")
    monkeypatch.setattr(citations, "_get", all_down)
    import pytest
    with pytest.raises(requests.RequestException):      # both indexes unreachable: an error, never "not found" and never "verified"
        citations.arxiv_lookup(["1706.03762"])
