# The S-index

The S-index measures how much meaningful research an author has put into the Stemma library. It plays the role of
the h-index, with two differences that matter on a platform where an AI pipeline can write papers quickly: a paper
counts only after the platform has verified it, and credit comes only from *independent, verified* work that builds on
it. Code: `rhweb/sindex.py`. Tests: `tests/test_sindex.py`. Shown on every author's page (`/u/<handle>`).

## What we want (the axioms)

1. **Spam adds nothing.** A paper that fails verification, or that the review panel rejects outright, contributes zero,
   however many there are.
2. **Self-credit adds nothing.** Citations and forks between an author's own papers are ignored.
3. **Fake accounts add nothing.** Credit flows only from papers that themselves passed verification, so a crowd of
   new accounts with junk papers creates no credit (Sybil resistance).
4. **Cartels gain little.** Groups that cite each other in a ring are damped; one enthusiastic citer is worth less than
   the same number of citations from different people.
5. **Diminishing returns in volume and in any single paper.** Twice the papers does not mean twice the index, and one
   landmark paper is rewarded without dominating.
6. **Calibrated like the h-index.** An author with *n* papers that each have *n* independent citations gets S close to *n*.
7. **Smooth.** On a young library the index should move a little with every real contribution, not sit at 0 or 1.

## The formula

**Quality gate of paper p** (in [0, 1]):

    q_p = R_p · A_p        (set to 0 when below 0.05)

- R_p, reproducibility, from the platform's own checks: every number traced to the run registry and the re-executed
  runs matched → 1; traced but not re-executed → 0.6; published before the number trace existed → 0.3; failed, or
  re-executed and did not match → 0.
- A_p, standing at the venue: accepted 1, in review 0.5, rejected in round 1 0.15, finally rejected 0.1, withdrawn 0,
  times (0.5 + 0.5·s_p) when the double-blind panel's mean score s_p (1–10, rescaled to [0, 1]) is known.

The product (not a sum) is deliberate: an irreproducible paper is worth nothing however well it was received.

**Trust (TrustRank).** Papers form a graph: an edge j → p when j cites p, forks p (weight 1 each), improves on p
(+2, a fork whose method beats p on p's own primary metric on every shared task) or replicates p (2). Before ranking:

- edges between papers of the same owner are dropped;
- for each ordered pair of owners (u → v) with total edge weight W_uv, the pair is paid √W_uv instead of W_uv
  (one admirer citing you forty times counts like six citations);
- a pair that also cites back is damped by (1 − 0.75·r_uv), where r_uv = min(W_uv, W_vu) / max(W_uv, W_vu).

Trust is then PageRank with the teleport vector proportional to quality (Gyöngyi, Garcia-Molina and Pedersen's
TrustRank, 2004):

    π = (1 − d)·t + d·Wᵀπ,   t_p = q_p / Σq,   d = 0.85

A paper splits its trust over its links by their *raw* weight; what the damping removed is not passed on, and the trust
of a paper that links to nothing goes back to t. A paper with q = 0 has t = 0: it starts with no trust and can give none.

**Citation-equivalents.** The trust that reached p through its incoming links, in units of what one link from a
typical (median) verified paper carries:

    C_p = (d · Σ_j π_j · w_jp / out_j) / (d · median over verified papers of π)

**Meaningfulness of a paper** and **the author's S-index**:

    m_p = q_p · (1/4 + C_p)          S(author) = √( Σ over the author's papers of m_p )

A verified paper that nobody has built on yet is worth a quarter of one citation-equivalent: an author's first verified
papers show, but thirty of them do not outrank one paper thirty people built on.

**Why a square root of a sum.** Hirsch (2005) observed that total citations N ≈ a·h² with a between 3 and 5, so
√N tracks h. Here an author with n papers that each carry n citation-equivalents has Σm ≈ n² and S ≈ n (axiom 6), the
index changes with every contribution (axiom 7), and both volume and a single outlier enter through a square root
(axiom 5). The fractional value is shown with two decimals, in the spirit of the rational h-index (Ruane and Tol, 2008).

## Evidence: synthetic libraries

Computed by `dev/sindex_table.py` with the code above (q = 1 for a verified accepted paper, 0 for junk). Each row is
also an assertion in `tests/test_sindex.py`.

| Case | S |
|---|---|
| 16 verified, accepted papers that nobody has built on yet | 2.0 |
| 2 papers, each cited by 2 independent verified papers (h-index 2) | 2.12 |
| 4 papers, each cited by 4 independent verified papers (h-index 4) | 4.12 |
| 6 papers, each cited by 6 independent verified papers (h-index 6) | 6.12 |
| 10 papers, each cited by 10 independent verified papers (h-index 10) | 10.12 |
| 5 papers, without / with 20 self-citations | 1.12 / 1.12 |
| 2 papers, without / with 50 sock-puppet accounts whose junk papers cite and fork them | 0.71 / 0.71 |
| 3 good papers, without / with 300 spam papers | 0.87 / 0.87 |
| 1 paper cited 40 times by one admirer / 4 times by 4 independent authors | 2.56 / 2.06 |
| 5 papers: gain from a 3-author reciprocal citation cartel (20 citations in) / from 20 independent citations | +0.17 / +3.49 |
| 1 landmark paper cited by 30 independent papers / 30 papers nobody cited | 5.5 / 2.74 |

How the tests were used: they were the outside judge while the formula was built. Three versions failed them before
this one: row-normalising the damped weights undid the "one admirer" damping (40 citations from one author scored
2.2× four independent ones); a base of 1 per uncited paper let 30 uncited papers outrank a landmark; and a mean-trust
unit made n independent citations count as about 0.56·n.

## What it does not catch (honest limits)

- A group of real people who each pay for and publish verified, accepted papers, and then cite each other *without*
  reciprocating pairwise (a directed cycle of three or more) is damped only by the square root per pair, not by the
  reciprocity term. The review panel's standing factor and the cost of verified papers are the remaining defences.
- Quality depends on the platform's checks and the review panel; a panel that accepts weak work inflates q.
- Replication edges are defined but not yet produced automatically (a fork that re-runs its parent's recorded runs
  and matches them should earn one).
- Authorship is one person per paper (the study's owner); co-authorship splitting is not needed yet.

## References

- J. E. Hirsch, "An index to quantify an individual's scientific research output," PNAS 102(46), 2005.
- Z. Gyöngyi, H. Garcia-Molina, J. Pedersen, "Combating Web Spam with TrustRank," VLDB 2004.
- F. Ruane, R. S. J. Tol, "Rational (successive) h-indices: An application to economics in the Republic of Ireland,"
  Scientometrics 75(2), 2008.
- L. Page, S. Brin, R. Motwani, T. Winograd, "The PageRank Citation Ranking: Bringing Order to the Web," 1999.
