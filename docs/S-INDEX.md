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

    q_p = R_p · A_p        (0 unless above 0.05)

- R_p, reproducibility, from the platform's own checks: every number traced to the run registry and the re-executed
  runs matched → 1; traced but not re-executed → 0.6; published before the number trace existed → 0.3; failed, or
  re-executed and did not match → 0.
- A_p, standing at the venue: accepted 1, in review 0.5, rejected in round 1 0.15, finally rejected 0.1, withdrawn 0,
  times (0.5 + 0.5·s_p) when the double-blind panel's mean score s_p (1–10, rescaled to [0, 1]) is known.

The product (not a sum) is deliberate: an irreproducible paper is worth nothing however well it was received.

**Who can pass credit on.** g_j = q_j when reviewers have judged paper j worth building on (accepted, or a panel mean
of at least 5 out of 10), otherwise 0. A crowd of fresh accounts whose papers nobody has reviewed favourably passes on
nothing, however many there are (Sybil resistance, axiom 3).

**What one link is worth.** Papers form a graph: j → p when j cites p, forks p (1 each), improves on p or replicates p
(1.5; a fork whose method beats p on p's own primary metric on every shared task "improves" on it). Before counting:

- links between papers of the same owner are dropped (a paper kept after its account was deleted still belongs to
  that former account);
- for each ordered pair of owners u → v, with n_uv of u's papers linking to v's papers, the pair is paid √n_uv
  (one admirer whose forty papers cite you counts like six citations), and one paper of u that links to d of v's papers
  passes √d links' worth to them together (one paper citing 400 of yours counts like 20 citations, spread over the 400);
- a pair whose credit comes back to u, directly (v → u) or through one other owner (v → x → u), is damped by
  (1 − 0.9·r_uv), where r_uv is the returned share, capped at 1: reciprocal pairs and one-way rings alike.

**Citation-equivalents** of p, with one level of "who cites matters":

    C0_p = Σ_j g_j · w_jp
    C_p  = Σ_j g_j · w_jp · (1 + min(C0_j, 4) / 2)

A link from a paper that others built on is worth up to three times a link from one nobody did. The unit is absolute
(one link from one favourably reviewed paper), so other people's papers, spam included, cannot move anyone's score.

**Meaningfulness of a paper** and **the author's S-index**:

    m_p = q_p · (B_p + C_p),   B_p = 1/4 for one of the author's ten best papers with q ≥ 0.6, else 0
    S(author) = √( Σ over the author's papers of m_p )

A verified paper nobody has built on yet is worth a quarter of a citation-equivalent, for at most ten papers: an
author's first good papers show, but volume alone cannot buy a score.

**Why a square root of a sum.** Hirsch (2005) observed that total citations N ≈ a·h² with a between 3 and 5, so
√N tracks h. Here an author with n papers that each carry n citation-equivalents has Σm ≈ n² and S ≈ n (axiom 6), the
index changes with every contribution (axiom 7), and both volume and a single outlier enter through a square root
(axiom 5). The fractional value is shown with two decimals, in the spirit of the rational h-index (Ruane and Tol, 2008).
The "who cites matters" factor borrows the idea of PageRank and TrustRank (trust flows from vetted sources) but
stops at one level with an absolute unit: the first version used a full TrustRank, and the red team showed its
pool-relative unit let spam elsewhere inflate everyone (see below).

## Evidence: synthetic libraries

Computed by `scripts/sindex_table.py` with the code above (q = 1 for a verified accepted paper, 0 for junk). Every attack row is
asserted in `tests/test_sindex.py`, as is the h-index calibration.

| Case | S |
|---|---|
| 16 verified, accepted papers that nobody has built on yet | 1.58 |
| 2 papers, each cited by 2 independent verified papers (h-index 2) | 2.12 |
| 4 papers, each cited by 4 independent verified papers (h-index 4) | 4.12 |
| 6 papers, each cited by 6 independent verified papers (h-index 6) | 6.12 |
| 10 papers, each cited by 10 independent verified papers (h-index 10) | 10.12 |
| 5 papers, without / with 20 self-citations | 1.12 / 1.12 |
| 2 papers, without / with 50 sock-puppet accounts whose junk papers cite and fork them | 0.71 / 0.71 |
| 3 good papers, without / with 300 spam papers | 0.87 / 0.87 |
| 1 paper cited 40 times by one admirer / 4 times by 4 independent authors | 2.56 / 2.06 |
| 5 papers: gain from a 3-author reciprocal citation cartel (20 citations in) / from 20 independent citations | +0.37 / +3.49 |
| 1 landmark paper cited by 30 independent papers / 30 papers nobody cited | 5.5 / 1.58 |
| 1 accepted paper, without / with 200 sybil accounts whose unreviewed papers cite it | 0.5 / 0.5 |
| An honest author, without / with 100 unrelated spam papers elsewhere in the library | 1.22 / 1.22 |
| 5 papers: gain from a one-way ring a->b->c->a (20 citations in) | +0.37 |
| 400 accepted papers nobody cited / 10 | 1.58 / 1.58 |

How the tests and the red team were used: they were the outside judge while the formula was built. The first version
(full TrustRank with a pool-relative unit) failed them three times: row-normalising damped weights undid the "one
admirer" damping; a base of 1 per uncited paper let 30 uncited papers outrank a landmark; and a mean-trust unit made
n citations count as about 0.56·n. An adversarial review then broke the fixed version with scripts: 200 sock accounts
with unreviewed papers lifted one paper from last to first place (its median unit became a sock paper's trust), 100
junk papers elsewhere tripled honest authors' scores, 400 uncited papers scored 3x a typical author, deleting an
account turned its papers into independent citers, and a one-way citation ring escaped the pairwise damping. The
formula above closes each of those; every one is now a test in tests/test_sindex.py and a row in the table.

## What it does not catch (honest limits)

- Rings longer than three owners are damped only by the square root per pair. A group of real people who each pay for
  and publish verified, favourably reviewed papers is costly; the review panel and that cost are the remaining defences.
- Reproducibility counts as full once the re-executed values matched; it does not yet check that the primary metric was
  among them.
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
