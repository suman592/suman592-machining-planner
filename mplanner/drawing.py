"""Read a drawing PDF: material note, toleranced sizes and thread callouts."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from .materials import Material, resolve_material


@dataclass
class Callouts:
    toleranced: set = field(default_factory=set)  # sizes with a tight tolerance, e.g. {3.30, 6.50}
    threads: set = field(default_factory=set)  # e.g. {"M6", "M4"}
    tolerance: dict = field(default_factory=dict)  # size -> "±0.06" / "+0.05/0"

    def to_dict(self):
        return {"toleranced": sorted(self.toleranced), "threads": sorted(self.threads), "tolerance": self.tolerance}


@dataclass
class Drawing:
    text: str = ""
    material_text: str = ""
    material: Material = field(default_factory=lambda: Material(status="unresolved"))
    callouts: Callouts = field(default_factory=Callouts)


MAT_RE = re.compile(r"MATERIAL\s*[:\-]\s*(.+)", re.IGNORECASE)
PM_RE = re.compile(r"(\d+\.\d+)\s*±\s*(0?\.\d+)")
UPPER_RE = re.compile(r"(?<![\d.])\+(0?\.\d+)(?![\d/])")
NUM_RE = re.compile(r"(?<![\d.+±-])\d+\.\d+")
INLINE_RE = re.compile(r"(\d+\.\d+)\s*\+(0?\.\d+)\s*/\s*-?0(?:\.0+)?")
THREAD_RE = re.compile(r"\bM(\d+(?:\.\d+)?)\s*[Xx×]\s*\d")


def parse_material_text(text: str) -> str:
    """The material note: the text after 'MATERIAL:' plus its wrapped continuation lines (first column only)."""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        m = MAT_RE.search(line)
        if not m:
            continue
        col = m.start()
        parts = [re.split(r"\s{3,}", m.group(1).strip())[0]]
        for nxt in lines[i + 1:i + 4]:
            seg = nxt[max(0, col - 4):].strip() if len(nxt) > col - 4 else ""
            seg = re.split(r"\s{3,}", seg)[0] if seg else ""
            if not seg or re.match(r"^\d+\.\s", seg) or seg.startswith("-"):
                if re.match(r"^\d+\.\s", seg):
                    break
                continue
            parts.append(seg)
        return " ".join(parts).strip()
    return ""


def parse_callouts(text: str) -> Callouts:
    c = Callouts()
    for v, t in PM_RE.findall(text):
        c.toleranced.add(round(float(v), 2))
        c.tolerance[f"{float(v):.2f}"] = f"±{t}"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        for m in UPPER_RE.finditer(line):
            col = m.start()
            for nxt in lines[i + 1:i + 3]:
                for n in NUM_RE.finditer(nxt):
                    if n.start() <= col + 6 and n.end() >= col - 14 and n.group(0) not in ("0.00", "0.0"):
                        v = round(float(n.group(0)), 2)
                        c.toleranced.add(v)
                        c.tolerance.setdefault(f"{v:.2f}", f"+{m.group(1)}/0")
                        break
                else:
                    continue
                break
    for v, up in INLINE_RE.findall(text):
        c.toleranced.add(round(float(v), 2))
        c.tolerance.setdefault(f"{float(v):.2f}", f"+{up}/0")
    c.threads = {"M" + n for n in THREAD_RE.findall(text)}
    return c


def pdf_text(pdf_bytes: bytes) -> str:
    """Text with layout kept. Poppler's pdftotext reads rotated and stacked callouts; pypdf is the fallback."""
    import shutil
    import subprocess

    if shutil.which("pdftotext"):
        try:
            r = subprocess.run(["pdftotext", "-layout", "-", "-"], input=pdf_bytes, capture_output=True, timeout=60)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            pass
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    out = []
    for page in reader.pages:
        try:
            out.append(page.extract_text(extraction_mode="layout"))
        except Exception:  # some PDFs fail in layout mode
            out.append(page.extract_text() or "")
    return "\n".join(out)


def read_drawing(pdf_bytes: bytes | None) -> Drawing:
    if not pdf_bytes:
        return Drawing()
    text = pdf_text(pdf_bytes)
    mat_text = parse_material_text(text)
    return Drawing(text=text, material_text=mat_text, material=resolve_material(mat_text), callouts=parse_callouts(text))
