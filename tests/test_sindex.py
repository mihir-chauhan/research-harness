"""The S-index on synthetic libraries: calibration against the h-index, monotonicity, and the attacks it must survive
(self-citation, sock-puppet rings, spam volume, a reciprocal citation cartel). docs/S-INDEX.md explains the math."""
import math

from rhweb import sindex


def lib(spec):
    """spec: {owner: [q, ...]} -> papers with ids owner-i."""
    return [{"id": f"{o}-{i}", "owner": o, "q": q} for o, qs in spec.items() for i, q in enumerate(qs)]


def S(papers, edges, who):
    return sindex.compute(papers, edges)["authors"][who]["S"]


def test_uncited_quality_papers_count_a_quarter_each():
    p = lib({"ann": [1.0] * 16})
    assert math.isclose(S(p, [], "ann"), 2.0, rel_tol=1e-6)


def test_calibrated_like_h_index_n_papers_with_n_independent_citations_each():
    for n in (2, 4, 6):
        papers = lib({"star": [1.0] * n})
        edges = []
        for i in range(n):
            for j in range(n):                       # every star paper cited once by n different independent authors
                cid = f"c{i}_{j}"
                papers.append({"id": cid, "owner": cid, "q": 1.0})
                edges.append({"src": cid, "dst": f"star-{i}", "kind": "cites"})
        s = S(papers, edges, "star")
        assert n * 0.8 <= s <= n * 1.6, (n, s)


def test_more_independent_citations_raise_s():
    base = lib({"ann": [1.0, 1.0], "bob": [1.0], "cat": [1.0]})
    one = [{"src": "bob-0", "dst": "ann-0", "kind": "cites"}]
    two = one + [{"src": "cat-0", "dst": "ann-0", "kind": "cites"}]
    assert S(base, [], "ann") < S(base, one, "ann") < S(base, two, "ann")


def test_self_citation_adds_nothing():
    p = lib({"ann": [1.0] * 5, "bob": [1.0]})
    selfish = [{"src": f"ann-{i}", "dst": f"ann-{j}", "kind": "cites"} for i in range(5) for j in range(5) if i != j]
    assert S(p, selfish, "ann") == S(p, [], "ann")


def test_sock_puppet_ring_of_junk_papers_gives_no_credit():
    p = lib({"ann": [1.0, 1.0]})
    edges = []
    for k in range(50):                              # fifty fake accounts, each a paper that failed the checks (q = 0)
        p.append({"id": f"puppet{k}", "owner": f"puppet{k}", "q": 0.0})
        edges += [{"src": f"puppet{k}", "dst": "ann-0", "kind": "cites"}, {"src": f"puppet{k}", "dst": "ann-1", "kind": "fork"}]
        edges += [{"src": f"puppet{k}", "dst": f"puppet{(k + 1) % 50}", "kind": "cites"}]
    assert math.isclose(S(p, edges, "ann"), S(lib({"ann": [1.0, 1.0]}), [], "ann"), rel_tol=1e-6)


def test_spam_volume_adds_nothing():
    honest = lib({"ann": [1.0, 1.0, 1.0]})
    spam = honest + [{"id": f"ann-x{i}", "owner": "ann", "q": 0.0} for i in range(300)]
    assert S(spam, [], "ann") == S(honest, [], "ann")
    # and rejected-but-reproducible padding counts far less than accepted work
    q_rej, _ = sindex.quality({"status": "rejected", "score": 2.0,
                               "provenance": {"integrity": {"ok": True, "runs_reexecuted": 2, "reexecution_matched": True}}})
    q_acc, _ = sindex.quality({"status": "accepted", "score": 9.0,
                               "provenance": {"integrity": {"ok": True, "runs_reexecuted": 2, "reexecution_matched": True}}})
    assert q_rej < 0.1 < 0.9 < q_acc


def test_irreproducible_papers_are_gated_out_whatever_their_standing():
    q, why = sindex.quality({"status": "accepted", "score": 9.5, "provenance": {"integrity": {"ok": False}}})
    assert q == 0 and why["reproducibility"] == 0
    q, _ = sindex.quality({"status": "accepted", "score": 9.5,
                           "provenance": {"integrity": {"ok": True, "runs_reexecuted": 3, "reexecution_matched": False}}})
    assert q == 0


def test_reciprocal_cartel_earns_much_less_than_independent_citers():
    # three real authors cite each other's papers 10 times each way vs. the same author cited 10 times by 10 strangers
    cartel = lib({"a": [1.0] * 5, "b": [1.0] * 5, "c": [1.0] * 5})
    ce = []
    for x, y in (("a", "b"), ("b", "a"), ("a", "c"), ("c", "a"), ("b", "c"), ("c", "b")):
        ce += [{"src": f"{x}-{i}", "dst": f"{y}-{j}", "kind": "cites"} for i in range(5) for j in range(2)]
    fair = lib({"a": [1.0] * 5}) + [{"id": f"s{k}", "owner": f"s{k}", "q": 1.0} for k in range(20)]
    fe = [{"src": f"s{k}", "dst": f"a-{k % 2}", "kind": "cites"} for k in range(20)]
    gain_cartel = S(cartel, ce, "a") - S(cartel, [], "a")
    gain_fair = S(fair, fe, "a") - S(fair, [], "a")
    assert gain_cartel < 0.5 * gain_fair, (gain_cartel, gain_fair)


def test_one_admirer_citing_forty_times_counts_like_a_few():
    p = lib({"ann": [1.0], "fan": [1.0] * 40, "x1": [1.0], "x2": [1.0], "x3": [1.0], "x4": [1.0]})
    fan = [{"src": f"fan-{i}", "dst": "ann-0", "kind": "cites"} for i in range(40)]
    four = [{"src": f"x{k}-0", "dst": "ann-0", "kind": "cites"} for k in (1, 2, 3, 4)]
    assert S(p, fan, "ann") < S(p, four, "ann") * 1.8


def test_a_landmark_paper_is_rewarded_but_does_not_dominate():
    p = lib({"lm": [1.0], "many": [1.0] * 30}) + [{"id": f"c{k}", "owner": f"c{k}", "q": 1.0} for k in range(30)]
    e = [{"src": f"c{k}", "dst": "lm-0", "kind": "cites"} for k in range(30)]
    s_lm, s_many = S(p, e, "lm"), S(p, e, "many")
    assert s_lm > s_many and s_lm / s_many < 2.5           # one paper thirty people built on beats thirty nobody did
