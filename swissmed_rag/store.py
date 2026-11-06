"""SQLite state: which documents are known, fetched, indexed or withdrawn."""
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  url TEXT PRIMARY KEY,
  pdf_url TEXT, doc_type TEXT, language TEXT, main_language TEXT,
  description TEXT, holder TEXT, period_start TEXT, bundle_date TEXT,
  status TEXT NOT NULL,            -- pending | fetched | parsed | indexed | withdrawn
  content_hash TEXT,
  first_seen TEXT, last_seen TEXT, valid_to TEXT, fetched_at TEXT, indexed_at TEXT
);
CREATE TABLE IF NOT EXISTS doc_auth (
  url TEXT NOT NULL, auth_id TEXT NOT NULL, PRIMARY KEY (url, auth_id)
);
CREATE INDEX IF NOT EXISTS doc_auth_id ON doc_auth(auth_id);
CREATE TABLE IF NOT EXISTS doc_meta (
  url TEXT PRIMARY KEY, substances TEXT, atc TEXT  -- JSON lists
);
CREATE TABLE IF NOT EXISTS chunks (
  url TEXT NOT NULL, idx INTEGER NOT NULL, section_key TEXT, section_title TEXT, text TEXT,
  PRIMARY KEY (url, idx)
);
CREATE TABLE IF NOT EXISTS pv_events (
  url TEXT NOT NULL, event_idx INTEGER NOT NULL, source_chunk_idx INTEGER,
  reaction_text TEXT NOT NULL, matched_terms TEXT NOT NULL,
  frequency TEXT, frequency_label TEXT, frequency_definition TEXT,
  source_text TEXT NOT NULL, ambiguous_frequency INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (url, event_idx)
);
-- both keyed by chunks.rowid; removed via drop_index_rows() when a doc is re-parsed
CREATE TABLE IF NOT EXISTS embeddings (chunk_id INTEGER PRIMARY KEY, vec BLOB NOT NULL);  -- float16, L2-normalised
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, generated_on TEXT, run_at TEXT,
  added INTEGER, changed INTEGER, withdrawn INTEGER, reactivated INTEGER, unchanged INTEGER
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def drop_index_rows(db, url):
    """Remove FTS and embedding rows of a document's chunks (call before replacing its chunks)."""
    ids = "SELECT rowid FROM chunks WHERE url=?"
    db.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({ids})", (url,))
    db.execute(f"DELETE FROM embeddings WHERE chunk_id IN ({ids})", (url,))


def sync_manifest(db, docs, generated_on=None):
    """Diff manifest docs against the DB. Returns a change report.

    - new url            -> pending
    - period_start moved -> pending again (content revised under the same url)
    - missing from manifest -> withdrawn (kept for history, valid_to set)
    - withdrawn url that returns -> pending
    The scope of the manifest filter must stay constant between runs,
    otherwise out-of-scope docs would be reported as withdrawn.
    """
    ts = now()
    report = {"added": [], "changed": [], "withdrawn": [], "reactivated": [], "unchanged": 0}
    seen = set()
    with db:
        for d in docs:
            seen.add(d.url)
            row = db.execute("SELECT status, period_start FROM docs WHERE url=?", (d.url,)).fetchone()
            meta = (d.pdf_url, d.doc_type, d.language, d.main_language, d.description,
                    d.holder, d.period_start, d.bundle_date)
            if row is None:
                db.execute(
                    "INSERT INTO docs(url,pdf_url,doc_type,language,main_language,description,holder,"
                    "period_start,bundle_date,status,first_seen,last_seen) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
                    (d.url, *meta, ts, ts))
                report["added"].append(d.url)
            else:
                if row["status"] == "withdrawn":
                    status, key = "pending", "reactivated"
                elif row["period_start"] != d.period_start:
                    status, key = "pending", "changed"
                else:
                    status, key = row["status"], None
                db.execute(
                    "UPDATE docs SET pdf_url=?,doc_type=?,language=?,main_language=?,description=?,holder=?,"
                    "period_start=?,bundle_date=?,status=?,last_seen=?,valid_to=NULL WHERE url=?",
                    (*meta, status, ts, d.url))
                if key:
                    report[key].append(d.url)
                else:
                    report["unchanged"] += 1
            db.execute("DELETE FROM doc_auth WHERE url=?", (d.url,))
            db.executemany("INSERT OR IGNORE INTO doc_auth VALUES(?,?)", [(d.url, a) for a in d.auth_ids])
        for (url,) in db.execute("SELECT url FROM docs WHERE status!='withdrawn'").fetchall():
            if url not in seen:
                db.execute("UPDATE docs SET status='withdrawn', valid_to=? WHERE url=?", (ts, url))
                report["withdrawn"].append(url)
        db.execute(
            "INSERT INTO sync_runs(generated_on,run_at,added,changed,withdrawn,reactivated,unchanged) "
            "VALUES(?,?,?,?,?,?,?)",
            (generated_on, ts, len(report["added"]), len(report["changed"]), len(report["withdrawn"]),
             len(report["reactivated"]), report["unchanged"]))
    return report
