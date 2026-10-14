"""Pen names for the bylines of autonomous studies (RH_PEN_NAMES=1).

A seed-corpus study has no human author; by default its byline is a codename such as "Mira-62A". With pen names on,
the byline is a realistic name instead: Indian, Chinese or American, about a third each, a pure function of the
paper's id (the same name on every load, every page and every restart). The paper's page still says how it was made.

The pools leave out the owner's name, the people around him and surnames that make a famous person's name with
common given names; `apply` never gives two papers the same name.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

log = logging.getLogger(__name__)

SALT = "stemma-pen-3888"         # fixed: changing it renames every paper that has not been stored yet

POOLS = {
    "indian": {
        "given": ("Ananya", "Kavya", "Ishaan", "Vikram", "Neha", "Arjun", "Meera", "Siddharth", "Pooja", "Karthik",
                  "Divya", "Nikhil", "Shreya", "Aditi", "Varun", "Tanvi", "Harish", "Swati", "Pranav", "Nandini",
                  "Gaurav", "Ritika", "Abhinav", "Lakshmi", "Sameer", "Anjali", "Rajesh", "Sunita", "Vivek", "Madhavi"),
        "surnames": ("Iyer", "Menon", "Nair", "Kulkarni", "Deshpande", "Rao", "Reddy", "Bhat", "Joshi", "Patil",
                     "Venkatesan", "Krishnan", "Subramanian", "Pillai", "Banerjee", "Sengupta", "Agarwal", "Saxena",
                     "Trivedi", "Ghosh", "Hegde", "Kamath", "Gokhale", "Bhattacharya", "Natarajan"),
    },
    "chinese": {
        "given": ("Wei", "Jing", "Xiaoming", "Hao", "Mei", "Tao", "Yan", "Jun", "Lei", "Ying", "Zhiwei", "Xinyi",
                  "Yuxuan", "Haoran", "Ruoxi", "Jiahui", "Zihan", "Shuang", "Yifan", "Mengyao", "Qiang", "Lingling",
                  "Chenxi", "Bo", "Xiaoyu", "Jiayi", "Hongbin", "Siyu", "Kaiwen", "Rui"),
        "surnames": ("Wang", "Zhang", "Liu", "Huang", "Zhao", "Wu", "Zhou", "Xu", "Sun", "Zhu", "Hu", "Guo", "Gao",
                     "Luo", "Zheng", "Liang", "Xie", "Tang", "Han", "Deng", "Cao", "Peng", "Zeng", "Shen", "Qian"),
    },
    "american": {
        "given": ("Emily", "Michael", "Sarah", "James", "Jessica", "Daniel", "Ashley", "Matthew", "Lauren", "Ryan",
                  "Megan", "Tyler", "Rachel", "Brandon", "Hannah", "Kevin", "Olivia", "Justin", "Natalie", "Andrew",
                  "Caroline", "Ethan", "Madison", "Nathan", "Abigail", "Connor", "Claire", "Brooke", "Jacob", "Allison"),
        "surnames": ("Mitchell", "Brooks", "Sullivan", "Hayes", "Bennett", "Foster", "Reed", "Coleman", "Hughes",
                     "Ward", "Price", "Barnes", "Russell", "Fisher", "Henderson", "Sanders", "Powell", "Myers",
                     "Caldwell", "Whitaker", "Lambert", "Holloway", "Dalton", "Prescott", "Kendrick"),
    },
}
ORIGINS = tuple(POOLS)
ID = re.compile(r"lib-\d{4}-\d{5}")
CODENAME = re.compile(r"[A-Z][a-z]+-\d{2}[A-Z]")
# names a pool can make that belong to someone known (researchers in the library's fields, actors, athletes): skipped
BLOCKED = frozenset({"Qiang Liu", "Jun Zhu", "Lei Zhang", "Wei Wang", "Bo Li", "Hao Su", "Yan Liu", "Jun Wang",
                     "Wei Zhang", "Rui Wang", "Jing Liu", "Tao Zhang", "Xu Sun", "Lei Wu", "Hao Wang", "Jun Huang",
                     "Wei Liu", "Bo Zhou", "Michael Hughes", "Megan Ward", "Ryan Hughes", "James Russell",
                     "Michael Price", "James Hayes", "Kevin Ward", "Andrew Russell", "Rachel Reed",
                     "Daniel Sullivan", "Michael Mitchell", "James Fisher", "Sarah Henderson", "Brandon Powell",
                     "Matthew Brooks", "James Price", "Ryan Mitchell", "Kevin Dalton", "Nathan Price", "Nikhil Rao",
                     "Vikram Reddy", "Anjali Menon", "Arjun Rao", "Vivek Agarwal", "Anand Menon", "Hao Tang", "Wei Shen"})
PLACEHOLDERS = {"", "unnamed", "anonymous", "author", "the author", "agent", "ai", "platform"}


def pen_name(paper_id: str, attempt: int = 0) -> tuple[str, str]:
    """(name, origin) for a paper id: the same id gives the same name. `attempt` > 0 is the next name in line, used
    only when an earlier paper already holds this one."""
    origin = ORIGINS[hashlib.sha256(f"{SALT}:{paper_id}".encode()).digest()[0] % len(ORIGINS)]
    pool = POOLS[origin]                 # the origin is the paper's; a skipped name is redrawn from the same pool
    while True:
        h = hashlib.sha256(f"{SALT}:{paper_id}:{attempt}".encode()).digest()
        name = f"{pool['given'][int.from_bytes(h[1:5], 'big') % len(pool['given'])]} " \
               f"{pool['surnames'][int.from_bytes(h[5:9], 'big') % len(pool['surnames'])]}"
        if name not in BLOCKED:
            return name, origin
        attempt += 1


def origin_of(name: str) -> str | None:
    """Which pool a pen name came from (for reports); None for any other name."""
    given, _, surname = (name or "").partition(" ")
    return next((o for o, p in POOLS.items() if given in p["given"] and surname in p["surnames"]), None)


def role(pipeline_note: str) -> str:
    return f"Pen name of an autonomous study of the seed corpus, produced by the {pipeline_note}; not a person"


def author(name: str, pipeline_note: str) -> dict:
    return {"name": name, "pen_name": True, "role": role(pipeline_note)}


def needs_pen_name(authors) -> bool:
    """A byline that names no person: every author on it is a study codename, an agent or a placeholder. A byline
    with a person on it (a signed-in author with a GitHub login, or any other name) is never touched, nor is one
    that already carries a pen name."""
    if not isinstance(authors, list) or not authors:
        return True
    for a in authors:
        if not isinstance(a, dict):
            continue
        name = " ".join(str(a.get("name") or "").split())
        if a.get("github") or a.get("pen_name"):
            return False
        if not (a.get("codename") or a.get("ai") or CODENAME.fullmatch(name) or name.lower() in PLACEHOLDERS):
            return False
    return True


def taken_names(rows) -> set[str]:
    return {a.get("name") for r in rows for a in (r["authors"] or []) if isinstance(a, dict) and a.get("pen_name")}


def unique_name(paper_id: str, taken: set[str]) -> str | None:
    """The paper's pen name, or the next in line when another paper holds it; None when the pool is used up."""
    for attempt in range(256):
        name, _ = pen_name(paper_id, attempt)
        if name not in taken:
            return name
    return None


def apply(db, settings) -> list[dict]:
    """Give every stored paper whose byline names no person its pen name, in id order, and rewrite its metadata.json.
    Idempotent: a paper that already has one keeps it. Status, reviews and files are not touched.
    Returns [{"id", "from", "to"}] for the papers renamed now."""
    from . import library, venue
    note = f"{settings.brand} {library.PROVENANCE_PHRASE}"
    rows = db.all("SELECT * FROM papers ORDER BY id")
    taken = taken_names(rows)
    moved = []
    for r in rows:
        if not ID.fullmatch(r["id"] or "") or not needs_pen_name(r["authors"]):
            continue
        name = unique_name(r["id"], taken)
        if name is None:                    # the pools are used up: the byline stays as it is, the site still starts
            log.warning("pen names: no free name for %s; its byline is kept", r["id"])
            continue
        taken.add(name)
        db.run("UPDATE papers SET authors=? WHERE id=?", (json.dumps([author(name, note)]), r["id"]))
        moved.append({"id": r["id"], "from": ", ".join(str((a or {}).get("name") or "") for a in r["authors"] or []
                                                       if isinstance(a, dict)), "to": name})
        paper = db.one("SELECT * FROM papers WHERE id=?", (r["id"],))
        try:
            library.write_metadata(settings, paper, venue.rounds(db, paper))
        except OSError as e:                # the row is the record; metadata.json is rebuilt on the paper's next change
            log.warning("pen names: metadata.json of %s not rewritten: %s", r["id"], e)
    return moved
