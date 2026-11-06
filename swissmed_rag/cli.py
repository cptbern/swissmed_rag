"""Commands:
  sync     <manifest.xml>   diff manifest against DB, print change report
  fetch                      download pending documents
  parse                      parse fetched documents into chunks + substance/ATC metadata
  index                      embed parsed docs (Ollama) + fill FTS5
  search   <query>           hybrid search
  basel    <substance...>    Basel-cocktail pathway table (CYP1A2/2B6/2C9/2C19/2D6/3A, P-gp) as markdown
  profile  <substance...>    retrieve metabolism/transport excerpts for several substances
  ask      <question>        answer a question with a local chat model (Ollama)
  inspect  <file.html>      show detected sections of a cached document
  status                     counts per status
"""
import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .fetch import cache_path, fetch_pending
from .manifest import parse_manifest
from .extract import extract_atc, extract_substances
from .parse import SECTION_PATTERNS, chunk_sections, parse_sections
from .ask import CHAT_MODEL, ask, ollama_chat
from .progress import NullProgress, make_progress
from .index import DEFAULT_MODEL, index_parsed, ollama_embed
from .pharmacovigilance import extract_adverse_events
from .profile import basel_table, profile
from .search import Searcher
from .store import connect, drop_index_rows, sync_manifest


def parse_fetched(db, cache_dir, progress=NullProgress):
    """Parse docs in status 'fetched': replace their chunks and metadata, mark 'parsed'."""
    n = no_sub = no_atc = 0
    rows = db.execute("SELECT url, description FROM docs WHERE status='fetched'").fetchall()
    with progress(len(rows), "parse") as bar:
        for url, desc in rows:
            bar.set(desc)
            html = cache_path(cache_dir, url).read_text(encoding="utf-8", errors="replace")
            secs = parse_sections(html)
            by_key = {}
            for s in secs:
                by_key.setdefault(s.key, s.text)
            subs = extract_substances(by_key.get("composition", ""))
            atc = extract_atc(by_key.get("properties", ""))
            no_sub += not subs
            no_atc += not atc
            with db:
                drop_index_rows(db, url)
                db.execute("DELETE FROM chunks WHERE url=?", (url,))
                db.executemany(
                    "INSERT INTO chunks VALUES(?,?,?,?,?)",
                    [(url, i, c.section_key, c.section_title, c.text) for i, c in enumerate(chunk_sections(secs))])
                db.execute("INSERT OR REPLACE INTO doc_meta VALUES(?,?,?)",
                           (url, json.dumps(subs, ensure_ascii=False), json.dumps(atc)))
                db.execute("UPDATE docs SET status='parsed' WHERE url=?", (url,))
            n += 1
            bar.advance()
    return n, no_sub, no_atc


def extract_pv(db, progress=NullProgress):
    """Rebuild structured adverse-effect records from stored adverse_effects chunks."""
    docs = db.execute(
        "SELECT DISTINCT d.url, d.description FROM docs d JOIN chunks c ON c.url=d.url "
        "WHERE d.status!='withdrawn' AND c.section_key='adverse_effects' ORDER BY d.url"
    ).fetchall()
    totals = {"documents": len(docs), "records": 0, "frequencies": 0, "ambiguous": 0}
    with progress(len(docs), "extract-pv") as bar:
        for url, description in docs:
            bar.set(description)
            chunks = db.execute(
                "SELECT idx, text FROM chunks WHERE url=? AND section_key='adverse_effects' ORDER BY idx",
                (url,),
            ).fetchall()
            text = "\n".join(chunk["text"] for chunk in chunks)
            source_lines = {
                line.strip(): chunk["idx"]
                for chunk in chunks
                for line in chunk["text"].splitlines()
                if line.strip()
            }
            records = extract_adverse_events(text)
            with db:
                db.execute("DELETE FROM pv_events WHERE url=?", (url,))
                db.executemany(
                    "INSERT INTO pv_events(url,event_idx,source_chunk_idx,reaction_text,matched_terms,"
                    "frequency,frequency_label,frequency_definition,source_text,ambiguous_frequency) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            url, i, source_lines.get(record.source_text.strip()), record.reaction_text,
                            json.dumps(record.matched_terms, ensure_ascii=False), record.frequency,
                            record.frequency_label, record.definition, record.source_text,
                            int(record.ambiguous_frequency),
                        )
                        for i, record in enumerate(records)
                    ],
                )
            totals["records"] += len(records)
            totals["frequencies"] += sum(bool(r.frequency) for r in records)
            totals["ambiguous"] += sum(r.ambiguous_frequency for r in records)
            bar.advance()
    return totals


def main(argv=None):
    ap = argparse.ArgumentParser(prog="swissmed_rag")
    ap.add_argument("--db", default="data/state.sqlite")
    ap.add_argument("--cache", default="data/html")
    ap.add_argument("--quiet", action="store_true", help="no progress line (fetch/parse/index); final summary only")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sync")
    p.add_argument("manifest")
    p.add_argument("--types", default="SmPC")
    p.add_argument("--domains", default="Human")
    p = sub.add_parser("fetch")
    p.add_argument("--limit", type=int)
    p.add_argument("--delay", type=float, default=0.2)
    p.add_argument("--like", action="append", help="only products whose name contains this text, repeatable")
    p.add_argument("--lang", action="append", help="only documents in this language, repeatable")
    sub.add_parser("parse")
    sub.add_parser("extract-pv")
    p = sub.add_parser("index")
    p.add_argument("--limit", type=int)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5)
    p.add_argument("--section", action="append", help="canonical section key, repeatable")
    p.add_argument("--atc", action="append", help="ATC code prefix, e.g. C01BD01 or N06A, repeatable")
    p.add_argument("--substance", action="append", help="substring of the Latin substance name, repeatable")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--lang", action="append", help="document language (default de); use 'all' for every language")
    p.add_argument("--json", action="store_true", help="print hits as a JSON array (full text)")
    p = sub.add_parser("profile")
    p.add_argument("substances", nargs="+", help="drug names or INNs to profile")
    p.add_argument("--lang", default="de", help="document language (default: de)")
    p.add_argument("--per-pathway", type=int, default=2, help="maximum excerpts per pathway (default: 2)")
    p = sub.add_parser("basel")
    p.add_argument("substances", nargs="+", help="drug names or INNs")
    p.add_argument("--lang", default="de")
    p = sub.add_parser("ask")
    p.add_argument("question")
    p.add_argument("--chat-model", default=CHAT_MODEL)
    p.add_argument("--model", default=DEFAULT_MODEL, help="embedding model")
    p.add_argument("--show-evidence", action="store_true")
    p.add_argument("--show-thinking", action="store_true", help="print the model's reasoning, if any (default: off)")
    sub.add_parser("status")
    p = sub.add_parser("inspect")
    p.add_argument("html")
    a = ap.parse_args(argv)

    if a.cmd == "inspect":
        secs = parse_sections(Path(a.html).read_text(encoding="utf-8", errors="replace"))
        for s in secs:
            print(f"[{s.key}] {s.title!r} ({len(s.text)} chars)")
        print(len(chunk_sections(secs)), "chunks")
        return
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    db = connect(a.db)
    if a.cmd == "sync":
        # parse_manifest is a generator returning generated_on; materialise it
        docs, gen = [], parse_manifest(a.manifest, tuple(a.domains.split(",")), tuple(a.types.split(",")))
        try:
            while True:
                docs.append(next(gen))
        except StopIteration as stop:
            generated_on = stop.value
        r = sync_manifest(db, docs, generated_on)
        print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in r.items()}))
    elif a.cmd == "fetch":
        r = fetch_pending(db, a.cache, a.delay, a.limit, like=a.like, languages=a.lang,
                          progress=make_progress(a.quiet))
        print(f"ok={r.ok} failed={r.failed} missing={len(r.missing)}")
        if r.failed:
            print("failed = temporary errors; run fetch again to retry them")
        for url in r.missing:
            print("missing (404/410, not on server):", url)
    elif a.cmd == "parse":
        print("parsed=%d missing_substance=%d missing_atc=%d" % parse_fetched(db, a.cache, make_progress(a.quiet)))
    elif a.cmd == "extract-pv":
        print(json.dumps(extract_pv(db, make_progress(a.quiet)), ensure_ascii=False))
    elif a.cmd == "index":
        print("indexed=%d" % index_parsed(db, lambda t: ollama_embed(t, a.model), limit=a.limit,
                                         progress=make_progress(a.quiet)))
    elif a.cmd == "search":
        bad = [x for x in (a.section or []) if x not in SECTION_PATTERNS]
        if bad:
            ap.error(f"unknown section {bad}; valid keys: {', '.join(SECTION_PATTERNS)}")
        sr = Searcher(db, lambda t: ollama_embed(t, a.model))
        hits = sr.search(a.query, a.k, a.section, a.substance,
                         None if a.lang == ["all"] else (a.lang or ["de"]), atc=a.atc)
        if a.json:
            print(json.dumps([asdict(h) for h in hits], ensure_ascii=False))
            return
        for h in hits:
            print(f"[{h.score:.4f}] {h.description} | {h.section_title}\n  {h.text[:300]!r}\n  {h.url}")
    elif a.cmd == "profile":
        if not 1 <= a.per_pathway <= 10:
            ap.error("--per-pathway must be between 1 and 10")
        print(json.dumps(profile(db, a.substances, a.lang, a.per_pathway), ensure_ascii=False, indent=2))
    elif a.cmd == "basel":
        print(basel_table(profile(db, a.substances, a.lang, 2)))
    elif a.cmd == "ask":
        answer, thinking, ev, drugs, intent = ask(
            db, a.question, chat=lambda s, u: ollama_chat(s, u, a.chat_model),
            embed=lambda t: ollama_embed(t, a.model))
        print(f"[intent: {intent}; recognised: " + "; ".join(f"{d.label} -> {', '.join(d.substances[:5])}" for d in drugs) + "]\n")
        if a.show_thinking and thinking:
            print("Thinking:\n" + thinking + "\n")
        print(answer)
        print("\nQuellen:")
        for e in ev:
            print(f"[{e.n}] {e.product} – {e.section}\n    {e.url}")
            if a.show_evidence:
                print("    " + e.text[:500].replace("\n", "\n    "))
    elif a.cmd == "status":
        for r in db.execute("SELECT status, count(*) n FROM docs GROUP BY status"):
            print(r["status"], r["n"])


if __name__ == "__main__":
    main()
