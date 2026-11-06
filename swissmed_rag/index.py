"""Embed parsed chunks (local Ollama model) and fill the FTS5 index."""
import json

import numpy as np
import requests

from .progress import NullProgress
from .store import drop_index_rows, now

DEFAULT_MODEL = "bge-m3"
OLLAMA = "http://localhost:11434"


def ollama_embed(texts, model=DEFAULT_MODEL, host=OLLAMA):
    r = requests.post(f"{host}/api/embed", json={"model": model, "input": texts}, timeout=600)
    r.raise_for_status()
    return r.json()["embeddings"]


def normalise(vecs):
    a = np.asarray(vecs, dtype=np.float32)
    return a / np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-12)


def index_parsed(db, embed=ollama_embed, batch=16, limit=None, progress=NullProgress):
    """Index docs in status 'parsed'. One transaction per doc, so a stopped run resumes cleanly."""
    urls = [r[0] for r in db.execute("SELECT url FROM docs WHERE status='parsed'")]
    if limit:
        urls = urls[:limit]
    with progress(len(urls), "index") as bar:
        for url in urls:
            desc = db.execute("SELECT description FROM docs WHERE url=?", (url,)).fetchone()[0]
            m = db.execute("SELECT substances FROM doc_meta WHERE url=?", (url,)).fetchone()
            subs = ", ".join(json.loads(m[0])) if m else ""
            rows = db.execute(
                "SELECT rowid, section_title, text FROM chunks WHERE url=? ORDER BY idx", (url,)).fetchall()
            bar.set(f"embedding {desc} ({len(rows)} chunks)")
            # context header makes a chunk self-describing for both retrieval methods
            texts = [f"{desc} ({subs}) | {title}\n{text}" for _, title, text in rows]
            vecs = []
            for i in range(0, len(texts), batch):
                vecs += embed(texts[i:i + batch])
            arr = normalise(vecs).astype(np.float16) if vecs else []
            with db:
                drop_index_rows(db, url)
                for (rowid, _, _), text, v in zip(rows, texts, arr):
                    db.execute("INSERT INTO embeddings VALUES(?,?)", (rowid, v.tobytes()))
                    db.execute("INSERT INTO chunks_fts(rowid, text) VALUES(?,?)", (rowid, text))
                db.execute("UPDATE docs SET status='indexed', indexed_at=? WHERE url=?", (now(), url))
            bar.advance()
    return len(urls)
