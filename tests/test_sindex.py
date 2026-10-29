"""The S-index on synthetic libraries: calibration against the h-index, monotonicity, and the attacks it must survive
(self-citation, sock-puppet rings, spam volume, a reciprocal citation cartel). docs/S-INDEX.md explains the math."""
import math

from rhweb import sindex


def lib(spec):
    """spec: {owner: [q, ...]} -> papers with ids owner-i."""
    return [{"id": f"{o}-{i}", "owner": o, "q": q} for o, qs in spec.items() for i, q in enumerate(qs)]


def S(papers, edges, who):
    return sindex.compute(papers, edges)["authors"][who]["S"]


def test_uncited_quality_papers_count_a_quarter_each_and_only_ten_of_them():
    assert math.isclose(S(lib({"ann": [1.0] * 4}), [], "ann"), 1.0, rel_tol=1e-6)
    assert S(lib({"ann": [1.0] * 400}), [], "ann") == S(lib({"ann": [1.0] * 10}), [], "ann")      # volume alone buys nothing more
    assert S(lib({"ann": [0.5] * 10}), [], "ann") == 0.0                                          # nor does unreviewed work


def test_sybil_accounts_with_unreviewed_papers_pass_on_nothing():
    base = lib({"t": [1.0]})
    for k in (50, 200):
        p = base + [{"id": f"s{i}", "owner": f"s{i}", "q": 0.3, "g": 0.0} for i in range(k)]
        e = [{"src": f"s{i}", "dst": "t-0", "kind": "cites"} for i in range(k)]
        assert S(p, e, "t") == S(base, [], "t")


def test_other_peoples_spam_cannot_move_anyones_score():
    honest = lib({"a": [1.0, 1.0], "b": [1.0]})
    e = [{"src": "b-0", "dst": "a-0", "kind": "cites"}]
    spam = honest + [{"id": f"x{i}", "owner": f"x{i}", "q": 0.2, "g": 0.0} for i in range(100)]
    assert S(honest, e, "a") == S(spam, e, "a")


def test_a_one_way_ring_is_damped_like_a_reciprocal_pair():
    ring = lib({"a": [1.0] * 5, "b": [1.0] * 5, "c": [1.0] * 5})
    e = []
    for x, y in (("a", "b"), ("b", "c"), ("c", "a")):
        e += [{"src": f"{x}-{i}", "dst": f"{y}-{j}", "kind": "cites"} for i in range(5) for j in range(4)]
    fair = lib({"a": [1.0] * 5}) + [{"id": f"s{k}", "owner": f"s{k}", "q": 1.0} for k in range(20)]
    fe = [{"src": f"s{k}", "dst": f"a-{k % 4}", "kind": "cites"} for k in range(20)]
    assert S(ring, e, "a") - S(ring, [], "a") < 0.3 * (S(fair, fe, "a") - S(fair, [], "a"))


def test_an_improvement_counts_more_than_a_citation():
    p = lib({"par": [1.0], "kid": [1.0]})
    cite = S(p, [{"src": "kid-0", "dst": "par-0", "kind": "cites"}], "par")
    imp = S(p, [{"src": "kid-0", "dst": "par-0", "kind": "fork"}, {"src": "kid-0", "dst": "par-0", "kind": "improves"}], "par")
    assert imp > cite


def test_a_deleted_account_stays_one_owner():
    p = lib({"t": [1.0]}) + [{"id": f"k{i}", "owner": "former:abc", "q": 1.0} for i in range(20)]
    e = [{"src": f"k{i}", "dst": "t-0", "kind": "cites"} for i in range(20)]
    one = lib({"t": [1.0]}) + [{"id": "k0", "owner": "former:abc", "q": 1.0}]
    assert S(p, e, "t") < S(one, e[:1], "t") * 2.5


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
    assert s_lm > s_many                                    # one paper thirty people built on beats thirty nobody did
    assert s_lm < 6.0                                       # and is worth about what thirty citations are (sqrt(30 + 1/4))


def test_one_paper_citing_many_papers_of_one_owner_is_capped():
    # a reviewed paper (q=1) citing 400 unreviewed papers of one owner (q=0.3): worth about sqrt(400) links, not 400
    p = lib({"spam": [0.3] * 400, "fan": [1.0]})
    e = [{"src": "fan-0", "dst": f"spam-{i}", "kind": "cites"} for i in range(400)]
    many = S(p, e, "spam")
    one = S(lib({"spam": [0.3], "fan": [1.0]}), [{"src": "fan-0", "dst": "spam-0", "kind": "cites"}], "spam")
    assert many < 3.0, many                                  # it was ~10.95 before the fan-out split (now sqrt(0.3 x 20))
    assert many <= one * math.sqrt(math.sqrt(400)) + 1e-6    # sqrt(d) links' worth in total, spread over the d papers
