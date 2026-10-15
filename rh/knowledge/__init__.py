"""Curated registry of what researchers in each field actually use: standard datasets, benchmarks,
simulators, baselines, metrics and evaluation protocol (see SCHEMA.md). One YAML file per field in
rh/knowledge/fields/. `rh know list | show <field> [subfield] | route "<seed>" | json`.

The registry is advice for the agent, not a substitute for the literature search: it names the
standard choices so a study does not invent an obscure benchmark, and every entry carries a
reference that can be checked.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

FIELDS_DIR = Path(__file__).resolve().parent / "fields"
LISTS = ("simulators", "benchmarks", "datasets", "baselines", "metrics")
STOP = {"a", "an", "the", "of", "for", "in", "on", "to", "and", "or", "with", "by", "from", "using", "based", "via",
        "is", "are", "be", "can", "how", "what", "that", "this", "new", "learning", "model", "models", "method"}


@lru_cache(maxsize=1)
def load_all() -> dict[str, dict]:
    out = {}
    for p in sorted(FIELDS_DIR.glob("*.yaml")):
        data = yaml.safe_load(p.read_text()) or {}
        data.setdefault("field", p.stem)
        out[data["field"]] = data
    return out


def validate(data: dict) -> list[str]:
    """Schema problems for one field file (empty list = valid)."""
    errs = []
    for k in ("field", "title", "summary", "subfields"):
        if not data.get(k):
            errs.append(f"missing {k}")
    for sf in data.get("subfields") or []:
        where = f"{data.get('field')}/{sf.get('id')}"
        for k in ("id", "name"):
            if not sf.get(k):
                errs.append(f"{where}: missing {k}")
        if not sf.get("quick_study"):
            errs.append(f"{where}: no quick_study entries")
        for lst in ("simulators", "benchmarks", "datasets", "baselines"):
            for it in sf.get(lst) or []:
                if not isinstance(it, dict) or not it.get("name"):
                    errs.append(f"{where}.{lst}: entry without a name")
                elif not (it.get("paper") or it.get("url") or it.get("code")):
                    errs.append(f"{where}.{lst}.{it['name']}: no paper/url/code reference")
                elif it.get("paper") and not re.match(r"^(arxiv:\d{4}\.\d{4,5}|arxiv:[a-z\-]+(\.[A-Z]{2})?/\d{7}|doi:10\.\S+)$", str(it["paper"])):
                    errs.append(f"{where}.{lst}.{it['name']}: paper must be arxiv:<id> or doi:<doi>, got {it['paper']!r}")
    return errs


def _tokens(s: str) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split() if w not in STOP and len(w) > 2}


def route(seed: str) -> list[tuple[float, str, str | None]]:
    """Rank (score, field, subfield) for a research seed by keyword overlap. Cheap and
    deterministic: the agent uses it as a starting point and may override it."""
    q = _tokens(seed)
    low = (seed or "").lower()
    scored = []
    for fid, f in load_all().items():
        fkw = [str(k).lower() for k in f.get("keywords") or []]
        fscore = sum(2.0 for k in fkw if k in low) + len(q & _tokens(f.get("title", ""))) * 1.0
        best_sub, best = None, 0.0
        for sf in f.get("subfields") or []:
            skw = [str(k).lower() for k in sf.get("keywords") or []]
            s = sum(3.0 for k in skw if k in low) + len(q & _tokens(sf.get("name", ""))) * 1.5
            names = " ".join(str(it.get("name", "")) for lst in LISTS for it in (sf.get(lst) or []) if isinstance(it, dict))
            s += len(q & _tokens(names)) * 1.0
            if s > best:
                best, best_sub = s, sf.get("id")
        total = fscore + best
        if total > 0:
            scored.append((total, fid, best_sub))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return scored


def subfield(field_id: str, sub_id: str | None) -> dict | None:
    f = load_all().get(field_id)
    if not f:
        return None
    for sf in f.get("subfields") or []:
        if sf.get("id") == sub_id:
            return sf
    return None


def context_for(seed: str, max_subfields: int = 3, cpu_only: bool = False) -> str:
    """Compact text block for an agent prompt: the registry entries most relevant to a seed. `cpu_only` leaves out
    the simulators, benchmarks and datasets marked `scale: gpu` or `scale: cluster`, so a CPU study is not offered them."""
    ranked = route(seed)[:max_subfields]
    if not ranked:
        return "(no registry match; rely on the literature search)"
    return "\n\n".join(render_field(fid, sid, cpu_only=cpu_only) for _, fid, sid in ranked)


def render_list() -> str:
    lines = []
    for fid, f in load_all().items():
        subs = ", ".join(sf.get("id", "?") for sf in f.get("subfields") or [])
        lines.append(f"{fid:<26} {f.get('title', '')}\n{'':<26} {subs}")
    return "\n".join(lines) or "(registry is empty)"


def _ref(it: dict) -> str:
    bits = [str(it[k]) for k in ("paper", "url", "code") if it.get(k)]
    return " | ".join(bits)


def render_field(field_id: str, sub_id: str | None = None, cpu_only: bool = False) -> str:
    f = load_all().get(field_id)
    if not f:
        raise SystemExit(f"unknown field {field_id!r}; try `rh know list`")
    lines = [f"# {f.get('title', field_id)} [{field_id}]", " ".join(str(f.get("summary", "")).split())]
    venues = ", ".join(v.get("name", "") for v in f.get("venues") or [])
    if venues:
        lines.append(f"venues: {venues}")
    for sf in f.get("subfields") or []:
        if sub_id and sf.get("id") != sub_id:
            continue
        lines.append(f"\n## {sf.get('name')} [{sf.get('id')}]")
        for lst in ("simulators", "benchmarks", "datasets", "baselines"):
            items = [it for it in sf.get(lst) or []
                     if not (cpu_only and isinstance(it, dict) and str(it.get("scale", "")).lower() in ("gpu", "cluster"))]
            if items:
                lines.append(f"{lst}:")
                for it in items:
                    extra = f" ({it['scale']})" if it.get("scale") else (f" ({it['year']})" if it.get("year") else "")
                    note = f" - {it['notes']}" if it.get("notes") else ""
                    lines.append(f"  - {it.get('name')}{extra} [{_ref(it)}]{note}")
        if sf.get("metrics"):
            lines.append("metrics: " + ", ".join(f"{m.get('name')} ({'higher' if m.get('higher_is_better', True) else 'lower'} is better)"
                                                 for m in sf["metrics"] if isinstance(m, dict)))
        for n in sf.get("protocol_notes") or []:
            lines.append(f"protocol: {n}")
        for q in sf.get("quick_study") or []:
            if isinstance(q, dict):
                lines.append(f"quick study: {q.get('name')}: {q.get('setup')} (packages: {', '.join(q.get('packages') or [])}; ~{q.get('minutes', '?')} min CPU)")
    return "\n".join(lines)
