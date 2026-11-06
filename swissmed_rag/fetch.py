"""Resumable, rate-limited download of pending HTML documents."""
import hashlib
import time
from typing import NamedTuple
from pathlib import Path

import requests

from .progress import NullProgress
from .store import now


def cache_path(cache_dir, url):
    return Path(cache_dir) / (hashlib.sha1(url.encode()).hexdigest() + ".html")


class FetchResult(NamedTuple):
    ok: int
    failed: int  # temporary errors (timeouts, 5xx, 429): rerunning fetch retries them
    missing: list  # URLs answering 404/410: listed in the manifest but not on the server


GONE = (404, 410)


def fetch_pending(db, cache_dir, delay=0.2, limit=None, retries=3, like=None, languages=None, progress=NullProgress):
    """Download docs with status 'pending'; store hash and mark 'fetched'.

    Re-running continues where it stopped. Unchanged content (same hash)
    for a re-fetched doc is restored to 'indexed' so it is not re-embedded.
    404/410 are not retried and are reported as 'missing'; such docs stay 'pending',
    so a later run re-checks them (one request each) in case the file appears.
    """
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    sql, params = "SELECT url, content_hash, indexed_at FROM docs WHERE status='pending'", []
    if like:  # case-insensitive substring match on the product name
        sql += " AND (" + " OR ".join("description LIKE ?" for _ in like) + ")"
        params += [f"%{x}%" for x in like]
    if languages:
        sql += f" AND language IN ({','.join('?' * len(languages))})"
        params += list(languages)
    rows = db.execute(sql, params).fetchall()
    if limit:
        rows = rows[:limit]
    session = requests.Session()
    ok = failed = 0
    missing = []
    with progress(len(rows), "fetch") as bar:
        for r in rows:
            url = r["url"]
            bar.set(url.rsplit("/", 1)[-1])
            for attempt in range(retries):
                try:
                    resp = session.get(url, timeout=60)
                    resp.raise_for_status()
                    break
                except requests.RequestException as e:
                    resp = None
                    if getattr(e.response, "status_code", None) in GONE:
                        missing.append(url)
                        break
                    bar.set(f"retry {attempt + 1}/{retries}: " + url.rsplit("/", 1)[-1])
                    time.sleep(2 ** attempt)
            if resp is None:
                gone = bool(missing) and missing[-1] == url
                failed += not gone
                bar.advance(failed=not gone)
                continue
            h = hashlib.sha256(resp.content).hexdigest()
            cache_path(cache_dir, url).write_bytes(resp.content)
            status = "indexed" if (r["content_hash"] == h and r["indexed_at"]) else "fetched"
            with db:
                db.execute("UPDATE docs SET status=?, content_hash=?, fetched_at=? WHERE url=?",
                           (status, h, now(), url))
            ok += 1
            bar.advance()
            time.sleep(delay)
    return FetchResult(ok, failed, missing)
