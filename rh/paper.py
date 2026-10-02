"""IEEE paper + thesis plumbing.

  rh paper init      copy the venue template (default ieee-icra) into project/paper (never overwrites)
  rh paper venues    list venue templates
  rh paper sync      regenerate tables/figures into paper/generated/ (tables .tex, figures .pdf) and
                     generated/values.tex, the \\rhval{key} macros for every recorded value
  rh paper build     compile with tectonic (preferred) or latexmk; prints warnings summary
  rh thesis init     copy thesis template
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .paths import TEMPLATES


def copy_tree_no_clobber(src: Path, dst: Path) -> list[Path]:
    made = []
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        q = dst / rel
        if p.is_dir():
            q.mkdir(parents=True, exist_ok=True)
        elif not q.exists():
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, q)
            made.append(q)
    return made


def paper_init(paper_dir: Path, venue: str = "ieee-icra") -> list[Path]:
    """Copy the venue skeleton, then the shared section files (never overwriting what exists)."""
    from .venues import get
    v = get(venue)
    made = copy_tree_no_clobber(TEMPLATES / "paper" / v["dir"], paper_dir)
    if v["dir"] != "ieee":  # sections and refs.bib are shared across venues
        made += copy_tree_no_clobber(TEMPLATES / "paper" / "ieee" / "sections", paper_dir / "sections")
        if not (paper_dir / "refs.bib").exists():
            shutil.copy2(TEMPLATES / "paper" / "ieee" / "refs.bib", paper_dir / "refs.bib")
            made.append(paper_dir / "refs.bib")
    return made


def thesis_init(thesis_dir: Path) -> list[Path]:
    return copy_tree_no_clobber(TEMPLATES / "thesis", thesis_dir)


def sync(tables_dir: Path, figures_dir: Path, paper_dir: Path) -> list[Path]:
    gen = paper_dir / "generated"
    gen.mkdir(parents=True, exist_ok=True)
    copied = []
    for p in list(tables_dir.glob("*.tex")) + list(figures_dir.glob("*.pdf")):
        q = gen / p.name
        shutil.copy2(p, q)
        copied.append(q)
    # The recorded-value macros are written last and from the registry alone: whatever a values.tex
    # in the workspace said before, the paper is compiled with what the runs logged.
    from . import numbers
    from .paths import ProjectPaths
    copied.append(numbers.write_values(ProjectPaths(paper_dir.parent)))
    return copied


def _which(*names):
    for n in names:
        if shutil.which(n):
            return n
    return None


def build(paper_dir: Path, main: str = "main.tex") -> tuple[int, str]:
    eng = _which("tectonic", "latexmk")
    if eng is None:
        return 127, ("no LaTeX engine found. Run setup.sh (installs tectonic to ~/.local/bin) or "
                     "`sudo apt install texlive-full latexmk`.")
    if eng == "tectonic":
        cmd = ["tectonic", "--keep-logs", "--keep-intermediates", "-Z", "search-path=generated", main]
    else:
        cmd = ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", main]
    proc = subprocess.run(cmd, cwd=paper_dir, capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    log = paper_dir / (Path(main).stem + ".log")
    warn = []
    if log.exists():
        for line in log.read_text(errors="ignore").splitlines():
            if "Warning" in line and ("undefined" in line.lower() or "overfull" in line.lower() or "Citation" in line):
                warn.append(line.strip())
    summary = out[-3000:]
    if warn:
        summary += "\n\n-- notable warnings --\n" + "\n".join(dict.fromkeys(warn))
    return proc.returncode, summary
