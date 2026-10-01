"""Paper venue templates.

A venue is a LaTeX skeleton under templates/paper/<dir>/ whose main.tex \\input{}s the shared
section files (sections/*.tex), so the same written content can be rebuilt for another venue.
`available: False` entries are slots: the official style files must be dropped into the directory
first (their licences do not all allow redistribution, so they are fetched, never vendored).
"""
from __future__ import annotations

VENUES = {
    "ieee-icra": {
        "name": "IEEE ICRA / IROS / RA-L (IEEEtran conference, two-column)", "dir": "ieee", "available": True,
        "columns": 2, "pages": "6 + references (ICRA), 8 for RA-L",
        "source": "IEEEtran class, bundled with TeX distributions (LPPL)"},
    "preprint": {
        "name": "Single-column preprint (article class)", "dir": "preprint", "available": True,
        "columns": 1, "pages": "no limit", "source": "LaTeX article class"},
    "iclr": {
        "name": "ICLR conference", "dir": "iclr", "available": False, "columns": 1, "pages": "9 + references",
        "source": "https://github.com/ICLR/Master-Template"},
    "icml": {
        "name": "ICML conference", "dir": "icml", "available": False, "columns": 2, "pages": "8 + references",
        "source": "https://icml.cc/Conferences/2026/AuthorInstructions"},
    "neurips": {
        "name": "NeurIPS conference", "dir": "neurips", "available": False, "columns": 1, "pages": "9 + references",
        "source": "https://neurips.cc/Conferences/2026/CallForPapers"},
    "corl": {
        "name": "CoRL conference", "dir": "corl", "available": False, "columns": 1, "pages": "8 + references",
        "source": "https://www.corl.org"},
}
DEFAULT = "ieee-icra"


def get(venue_id: str | None) -> dict:
    vid = venue_id or DEFAULT
    if vid not in VENUES:
        raise SystemExit(f"unknown venue {vid!r}; choose from {sorted(VENUES)}")
    v = dict(VENUES[vid], id=vid)
    if not v["available"]:
        raise SystemExit(f"venue template {vid!r} is not installed yet. Put the official style files in "
                         f"templates/paper/{v['dir']}/ (source: {v['source']}) with a main.tex that \\input{{}}s "
                         f"sections/*.tex, then set available: True in rh/venues.py.")
    return v


def listing() -> list[dict]:
    return [dict(v, id=k) for k, v in VENUES.items()]


def render() -> str:
    lines = []
    for v in listing():
        lines.append(f"{'[x]' if v['available'] else '[ ]'} {v['id']:<10} {v['name']}  ({v['columns']} col, {v['pages']})")
    lines.append("\n[x] installed   [ ] slot: add the official style files to enable")
    return "\n".join(lines)
