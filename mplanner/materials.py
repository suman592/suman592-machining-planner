"""CERATIZIT material library: map a drawing's material text to an ISO subgroup."""
from __future__ import annotations

import functools
import pathlib
import re
from dataclasses import asdict, dataclass

import yaml

DATA = pathlib.Path(__file__).parent / "data" / "materials.yaml"


@functools.lru_cache(maxsize=1)
def library() -> dict:
    return yaml.safe_load(DATA.read_text(encoding="utf-8"))


@dataclass
class Material:
    status: str  # resolved | unresolved
    designation: str | None = None
    subgroup: str | None = None
    iso: str | None = None
    name: str | None = None
    rm: float | None = None
    kc11: float | None = None
    mc: float | None = None
    condition: str | None = None
    hardness_hrc: tuple | None = None
    source_text: str = ""

    def to_dict(self):
        d = asdict(self)
        d["hardness_hrc"] = list(self.hardness_hrc) if self.hardness_hrc else None
        return d


def _alias_regex(alias: str) -> re.Pattern:
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", alias.strip())]
    body = r"[\s\-]?".join(parts)
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![0-9])", re.IGNORECASE)


@functools.lru_cache(maxsize=1)
def _alias_index():
    idx = []
    for g in library()["grades"]:
        for a in g["aliases"]:
            idx.append((len(a), _alias_regex(a), g))
    idx.sort(key=lambda x: -x[0])
    return idx


COND_RE = re.compile(r"\b(H\s?(?:900|925|1025|1075|1150))|CONDITION\s+A\b", re.IGNORECASE)
HRC_RANGE_RE = re.compile(r"(\d{2})\s*(?:-|–|TO)\s*(\d{2})\s*HRC", re.IGNORECASE)
HRC_ONE_RE = re.compile(r"(\d{2})\s*HRC|HRC\s*(\d{2})", re.IGNORECASE)


def _hardness(text: str, condition: str | None):
    m = HRC_RANGE_RE.search(text)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = HRC_ONE_RE.search(text)
    if m:
        v = int(m.group(1) or m.group(2))
        return (v, v)
    if condition:
        c = library()["conditions"].get(condition)
        return tuple(c) if c else None
    return None


def from_subgroup(subgroup: str, hardness_hrc=None, designation=None, condition=None, source_text="") -> Material:
    sg = library()["subgroups"].get(subgroup)
    if sg is None:
        return Material(status="unresolved", source_text=source_text)
    return Material(status="resolved", designation=designation or sg["name"], subgroup=subgroup, iso=sg["iso"],
                    name=sg["name"], rm=sg["rm"], kc11=sg["kc11"], mc=sg["mc"], condition=condition,
                    hardness_hrc=tuple(hardness_hrc) if hardness_hrc else None, source_text=source_text)


def resolve_material(text: str) -> Material:
    """Resolve free material text (e.g. a drawing note) to the library. No default is ever assumed."""
    text = text or ""
    if not text.strip():
        return Material(status="unresolved")
    norm = text.replace("PHH", "PH H")
    for _, rx, grade in _alias_index():
        if rx.search(norm):
            cm = COND_RE.search(norm)
            cond = None
            if cm:
                cond = (cm.group(1) or "CONDITION A").upper().replace(" ", "")
                cond = "CONDITION A" if cond.startswith("CONDITION") else cond
            return from_subgroup(grade["subgroup"], _hardness(norm, cond), grade["designation"], cond, text.strip())
    return Material(status="unresolved", source_text=text.strip())
