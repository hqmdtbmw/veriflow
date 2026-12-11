"""VeriFlow lookup — paragraph-level BM25 over local task files.

Stdlib only. Indexes the text extracted by digest.py, split into
paragraphs, and returns the top-k paragraphs for a query. No embeddings,
no network, no external index — the point is that retrieval over a
50-file task folder must work offline and deterministically.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from digest import TaskDigest  # noqa: F401  (re-exported for callers)


@dataclass
class Hit:
    path: str
    para_idx: int
    score: float
    text: str


_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an the and or of to in on for with is are was were be by at as it "
    "this that from".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


class BM25Index:
    """Classic BM25 (k1=1.5, b=0.75) over paragraphs."""

    def __init__(self, docs: list[tuple[str, str]]):
        # docs: list of (path, paragraph text)
        self.docs = docs
        self.doc_tokens = [tokenize(t) for _, t in docs]
        self.doc_len = [len(t) for t in self.doc_tokens]
        self.avg_len = sum(self.doc_len) / max(1, len(self.doc_len))
        df: dict[str, int] = {}
        for toks in self.doc_tokens:
            for t in set(toks):
                df[t] = df.get(t, 0) + 1
        self.df = df
        self.n_docs = len(docs)

    def search(self, query: str, k: int = 5) -> list[Hit]:
        q = tokenize(query)
        if not q or not self.docs:
            return []
        scored: list[tuple[float, int]] = []
        for i, toks in enumerate(self.doc_tokens):
            if not toks:
                continue
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            dl = self.doc_len[i] or 1
            s = 0.0
            for term in set(q):
                if term not in tf:
                    continue
                idf = math.log(1 + (self.n_docs - self.df.get(term, 0) + 0.5)
                               / (self.df.get(term, 0) + 0.5))
                f = tf[term]
                s += idf * (f * 2.5) / (f + 1.5 * (1 - 0.75 + 0.75 * dl / self.avg_len))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        out = []
        for s, i in scored[:k]:
            path, text = self.docs[i]
            out.append(Hit(path=path, para_idx=i, score=round(s, 3), text=text[:600]))
        return out


def build_index(dig: TaskDigest) -> BM25Index:
    docs: list[tuple[str, str]] = []
    for f in dig.files:
        if not f.extractable or not f.text.strip():
            continue
        for para in re.split(r"\n\s*\n", f.text):
            para = " ".join(para.split())
            if len(para) >= 40:
                docs.append((f.path, para))
    return BM25Index(docs)
