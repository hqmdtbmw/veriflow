"""VeriFlow digest — scan a PLE task folder and build a structured summary.

Stdlib only. Best-effort text extraction:
  * .md / .txt / .csv / .json / .py — read as text
  * .docx — unzip and pull <w:t> runs
  * .pdf — decompress FlateDecode streams and pull text in parentheses
Everything else is listed by name/size/type so the agent knows it exists
even when its content cannot be read offline.
"""

from __future__ import annotations

import os
import re
import zipfile
import zlib
from dataclasses import dataclass, field


TEXT_EXTS = {".md", ".txt", ".csv", ".json", ".py", ".yaml", ".yml", ".xml"}
MAX_TEXT_CHARS = 200_000


@dataclass
class TaskFile:
    path: str          # path relative to task root
    kind: str          # pdf / docx / text / cad / model / data / other
    size: int
    text: str = ""     # extracted text ("" when not extractable)
    extractable: bool = False


@dataclass
class TaskDigest:
    root: str
    files: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    discipline_hint: str = "unknown"
    summary: str = ""

    def by_kind(self, kind: str):
        return [f for f in self.files if f.kind == kind]


def _kind_for(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext in TEXT_EXTS:
        return "text"
    if ext in {".dxf", ".dwg"}:
        return "cad"
    if ext in {".ifc", ".step", ".stp"}:
        return "model"
    if ext in {".xlsx", ".xls"}:
        return "data"
    return "other"


def _extract_docx(path: str) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "replace")
    except Exception:
        return ""
    runs = re.findall(r"<w:t[^>]*>(.*?)</w:t>", xml, flags=re.S)
    text = " ".join(runs)
    return re.sub(r"\s+", " ", text)[:MAX_TEXT_CHARS]


def _extract_pdf(path: str) -> str:
    """Best-effort: decompress Flate streams, pull literal strings."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return ""
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, flags=re.S):
        blob = m.group(1)
        try:
            blob = zlib.decompress(blob)
        except zlib.error:
            pass
        # literal strings in parentheses
        for s in re.findall(rb"\((?:[^()\\]|\\.)*\)", blob):
            try:
                chunks.append(s[1:-1].decode("latin-1"))
            except Exception:
                continue
    text = " ".join(chunks)
    text = re.sub(r"\\[()\\]", "", text)
    return re.sub(r"\s+", " ", text)[:MAX_TEXT_CHARS]


def _extract_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(MAX_TEXT_CHARS)
    except OSError:
        return ""


def _discipline_hint(files) -> str:
    hay = " ".join(f.path.lower() + " " + f.text[:2000].lower() for f in files)
    scores = {
        "electrical": ["feeder", "panel", "nec", "circuit", "breaker", "conduit",
                       "voltage", "ampacity", "wire schedule", "load schedule"],
        "structural": ["beam", "column", "rebar", "concrete", "load case",
                       "shear", "moment", "foundation", "steel"],
        "civil": ["geotech", "boring", "soil", "grading", "stormwater",
                  "retention", "culvert", "excavation"],
        "mechanical": ["hvac", "duct", "chiller", "boiler", "cfm", "airflow",
                       "plumbing", "pump"],
    }
    best, best_n = "unknown", 0
    for name, keys in scores.items():
        n = sum(hay.count(k) for k in keys)
        if n > best_n:
            best, best_n = name, n
    return best


def digest_task(root: str) -> TaskDigest:
    files: list[TaskFile] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            kind = _kind_for(name)
            try:
                size = os.path.getsize(full)
            except OSError:
                size = 0
            text, extractable = "", False
            if kind == "text":
                text = _extract_text(full)
                extractable = bool(text.strip())
            elif kind == "docx":
                text = _extract_docx(full)
                extractable = bool(text.strip())
            elif kind == "pdf":
                text = _extract_pdf(full)
                extractable = bool(text.strip())
            files.append(TaskFile(path=rel, kind=kind, size=size,
                                  text=text, extractable=extractable))
    counts: dict[str, int] = {}
    for f in files:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    counts["total"] = len(files)
    dig = TaskDigest(root=root, files=files, counts=counts)
    dig.discipline_hint = _discipline_hint(files)
    extractable = sum(1 for f in files if f.extractable)
    dig.summary = (
        f"{len(files)} files ({', '.join(f'{k}:{v}' for k, v in sorted(counts.items()) if k != 'total')}); "
        f"{extractable} text-extractable; discipline hint: {dig.discipline_hint}."
    )
    return dig


def digest_to_text(dig: TaskDigest, max_chars: int = 8000) -> str:
    lines = [f"Task folder: {dig.root}", dig.summary, ""]
    for f in dig.files:
        lines.append(f"- [{f.kind}] {f.path} ({f.size} bytes)"
                     + (" [text]" if f.extractable else ""))
    for f in dig.files:
        if f.extractable and f.text.strip():
            lines.append(f"\n--- {f.path} ---\n{f.text[:2000]}")
    out = "\n".join(lines)
    return out[:max_chars]
