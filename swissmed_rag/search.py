"""Hybrid retrieval: FTS5 (BM25) + dense vectors, merged with reciprocal rank fusion."""
import re
from dataclasses import dataclass

import numpy as np

from .index import normalise, ollama_embed


@dataclass
class Hit:
    chunk_id: int
    url: str
    description: str
    section_key: str
    section_title: str
    text: str
    score: float


def _stem(name):
    """Tolerate English/INN vs Latin endings ('amiodarone' matches 'Amiodaroni hydrochloridum')."""
    name = name.strip().lower()
    return name[: max(5, len(name) - 3)]


class Searcher:
    def __init__(self, db, embed=ollama_embed):
        self.db, self.embed = db, embed
        self._ids = self._mat = None

    def _load(self):
        rows = self.db.execute(
            "SELECT e.chunk_id, e.vec FROM embeddings e JOIN chunks c ON c.rowid=e.chunk_id "
            "JOIN docs d ON d.url=c.url WHERE d.status!='withdrawn' ORDER BY e.chunk_id").fetchall()
        self._ids = np.array([r[0] for r in rows], dtype=np.int64)
        self._mat = (np.vstack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
                     if rows else np.zeros((0, 1), np.float32))

    def reload(self):
        """Call after (re)indexing in a long-running process."""
        self._ids = self._mat = None

    def _allowed_sql(self, sections, substances, languages, urls=None, atc=None):
        sql = ("SELECT c.rowid FROM chunks c JOIN docs d ON d.url=c.url "
               "LEFT JOIN doc_meta m ON m.url=c.url WHERE d.status!='withdrawn'")
        params = []
        if sections:
            sql += f" AND c.section_key IN ({','.join('?' * len(sections))})"
            params += list(sections)
        if urls:
            sql += f" AND c.url IN ({','.join('?' * len(urls))})"
            params += list(urls)
        if languages:
            sql += f" AND d.language IN ({','.join('?' * len(languages))})"
            params += list(languages)
        if substances:
            sql += " AND (" + " OR ".join("m.substances LIKE ?" for _ in substances) + ")"
            params += [f"%{_stem(s)}%" for s in substances]
        if atc:
            sql += " AND (" + " OR ".join("m.atc LIKE ?" for _ in atc) + ")"
            params += [f'%"{a.strip().upper()}%' for a in atc]
        return sql, params

    def search(self, query, k=8, sections=None, substances=None, languages=("de",), pool=100, urls=None, atc=None):
        """languages: document languages to include (default German; None = all). sections: canonical section keys (e.g. ['interactions']); substances: Latin names, substring match; urls: restrict to these documents; atc: ATC code prefixes (e.g. C01BD)."""
        if self._ids is None:
            self._load()
        allowed_sql, params = self._allowed_sql(sections, substances, languages, urls, atc)

        # lexical
        terms = re.findall(r"\w+", query)
        lex = []
        if terms:
            match = " OR ".join(f'"{t}"' for t in terms)
            lex = [r[0] for r in self.db.execute(
                f"SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? AND rowid IN ({allowed_sql}) "
                "ORDER BY rank LIMIT ?", (match, *params, pool))]

        # dense
        dense = []
        if len(self._ids):
            q = normalise(self.embed([query]))[0]
            scores = self._mat @ q
            if sections or substances or languages or urls or atc:
                ok = {r[0] for r in self.db.execute(allowed_sql, params)}
                scores = np.where(np.isin(self._ids, list(ok)), scores, -np.inf)
            top = np.argsort(-scores)[:pool]
            dense = [int(self._ids[i]) for i in top if np.isfinite(scores[i])]

        fused = {}
        for ranking in (lex, dense):
            for rank, cid in enumerate(ranking):
                fused[cid] = fused.get(cid, 0.0) + 1.0 / (60 + rank)
        best = sorted(fused.items(), key=lambda x: -x[1])[:k]
        hits = []
        for cid, score in best:
            r = self.db.execute(
                "SELECT c.url, d.description, c.section_key, c.section_title, c.text FROM chunks c "
                "JOIN docs d ON d.url=c.url WHERE c.rowid=?", (cid,)).fetchone()
            hits.append(Hit(cid, *r, score))
        return hits
