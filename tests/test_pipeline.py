from swissmed_rag.manifest import Doc
from swissmed_rag.parse import chunk_sections, parse_sections
from swissmed_rag.store import connect, sync_manifest


def doc(url, start="2025-01-01T00:00:00"):
    return Doc(url, None, "SmPC", "Human", "de", "de", "X", start, "", "H", ["1", "2"])


def test_sync_lifecycle(tmp_path):
    db = connect(tmp_path / "s.sqlite")
    r = sync_manifest(db, [doc("a"), doc("b")])
    assert len(r["added"]) == 2
    db.execute("UPDATE docs SET status='indexed'")
    r = sync_manifest(db, [doc("a", "2026-01-01T00:00:00")])
    assert r["changed"] == ["a"] and r["withdrawn"] == ["b"]
    r = sync_manifest(db, [doc("a", "2026-01-01T00:00:00"), doc("b")])
    assert r["reactivated"] == ["b"] and r["unchanged"] == 1


def test_sections():
    html = """<body><p><b>Kontraindikationen</b></p><p>Überempfindlichkeit.</p>
    <p><b>Interaktionen</b></p><p>Lithium erhöht.</p>
    <table><tr><td>Häufig</td><td>Übelkeit</td></tr></table></body>"""
    secs = parse_sections(html)
    assert [s.key for s in secs] == ["contraindications", "interactions"]
    assert "| Häufig | Übelkeit |" in secs[1].text
    assert chunk_sections(secs)


def test_fr_headings_exact_match():
    html = """<body><p>Contre-indications</p><p>• Hypersensibilité</p>
    <p>Posologie usuelle</p><p>Adultes</p>
    <p>Grossesse, Allaitement</p><p>Texte.</p></body>"""
    secs = parse_sections(html)
    assert [s.key for s in secs] == ["contraindications", "pregnancy"]
    assert "Posologie usuelle" in secs[0].text


def test_extract_de():
    from swissmed_rag.extract import extract_atc, extract_substances
    comp = "Wirkstoffe\nRiluzolum\nHilfsstoffe\nSorbitolum, Aqua.\nDarreichungsform und Wirkstoffmenge pro Einheit\nSuspension"
    assert extract_substances(comp) == ["Riluzolum"]
    assert extract_atc("ATC-Code\nN07XX02\nWirkungsmechanismus") == ["N07XX02"]
    assert extract_substances("Wirkstoffe\nAmlodipinum (ut Amlodipini besilas), Valsartanum.\nHilfsstoffe\nX") == [
        "Amlodipinum (ut Amlodipini besilas)", "Valsartanum"]
    assert extract_atc("Code ATC: C09DB01 et X") == ["C09DB01"]
    assert extract_atc("kein code") == []


def test_extract_substance_label_split_by_html_spans():
    from swissmed_rag.extract import extract_substances

    composition = """Wirkstoffe
Hydroxycarbamid ( rec. INN), [auch Hydroxyurea (USAN, BAN)]
Hilfsst off e
Citronensäure (E330), Natriummonohydrogenphosphat (E339), Magnesiumstearat (E572)
"""
    assert extract_substances(composition) == [
        "Hydroxycarbamid ( rec. INN), [auch Hydroxyurea (USAN, BAN)]"
    ]


def test_dosage_form_title_de():
    secs = parse_sections("<body><p>Zusammensetzung</p><p>Wirkstoffe</p><p>Darreichungsform und Wirkstoffmenge pro Einheit</p><p>Tabl.</p></body>")
    assert [s.key for s in secs] == ["composition", "dosage_form"]


def test_parse_fetched(tmp_path):
    from swissmed_rag.cli import parse_fetched
    from swissmed_rag.fetch import cache_path
    db = connect(tmp_path / "s.sqlite")
    sync_manifest(db, [doc("u1")])
    html = ("<body><p>Zusammensetzung</p><p>Wirkstoffe</p><p>Riluzolum</p><p>Hilfsstoffe</p><p>X</p>"
            "<p>Eigenschaften/Wirkungen</p><p>ATC-Code</p><p>N07XX02</p></body>")
    cache_path(tmp_path, "u1").write_text(html)
    db.execute("UPDATE docs SET status='fetched'")
    assert parse_fetched(db, tmp_path) == (1, 0, 0)
    assert db.execute("SELECT substances, atc FROM doc_meta").fetchone()[:] == ('["Riluzolum"]', '["N07XX02"]')
    assert db.execute("SELECT status FROM docs").fetchone()[0] == "parsed"


def test_heading_split_over_spans():
    h = "<body><p><span>Eigenschaften/</span><span>Wirkungen</span></p><p>ATC-Code</p><p>L01XX05</p></body>"
    secs = parse_sections(h)
    assert [s.key for s in secs] == ["properties"]


def test_div_section_headings_and_leading_hyphen():
    html = """<body><div>Zusammensetzung</div><div>Wirkstoffe Kohlenmonoxid, Helium</div>
    <div>Indikationen/Anwendungsmöglichkeiten</div><div>Behandlung.</div>
    <div>-Interaktionen</div><div>Keine bekannt.</div></body>"""
    secs = parse_sections(html)
    assert [s.key for s in secs] == ["composition", "indications", "interactions"]
    assert "Behandlung" in secs[1].text
    assert "Keine bekannt" in secs[2].text


def test_inline_active_substance_label():
    from swissmed_rag.extract import extract_substances

    text = "Wirkstoffe Mirabegron\nHilfsstoffe Macrogol, Hydroxypropylcellulose"
    assert extract_substances(text) == ["Mirabegron"]



def _fake_embed(texts, dim=64):
    import zlib
    out = []
    for t in texts:
        v = [0.0] * dim
        for w in t.lower().split():
            v[zlib.crc32(w.encode()) % dim] += 1.0
        out.append(v)
    return out


def test_index_and_search(tmp_path):
    from swissmed_rag.cli import parse_fetched
    from swissmed_rag.fetch import cache_path
    from swissmed_rag.index import index_parsed
    from swissmed_rag.search import Searcher
    db = connect(tmp_path / "s.sqlite")
    pages = {
        "u1": "<body><p>Zusammensetzung</p><p>Wirkstoffe</p><p>Lithium carbonicum</p><p>Hilfsstoffe</p><p>X</p>"
              "<p>Interaktionen</p><p>NSAR erhöhen den Lithiumspiegel.</p></body>",
        "u2": "<body><p>Zusammensetzung</p><p>Wirkstoffe</p><p>Ibuprofenum</p><p>Hilfsstoffe</p><p>X</p>"
              "<p>Kontraindikationen</p><p>Magengeschwür.</p></body>",
    }
    sync_manifest(db, [doc(u) for u in pages])
    for u, h in pages.items():
        cache_path(tmp_path, u).write_text(h)
    db.execute("UPDATE docs SET status='fetched'")
    parse_fetched(db, tmp_path)
    assert index_parsed(db, _fake_embed) == 2
    sr = Searcher(db, _fake_embed)
    hits = sr.search("Lithiumspiegel NSAR", k=3)
    assert hits and hits[0].section_key == "interactions"
    assert all(h.section_key == "contraindications" for h in sr.search("Magengeschwür", sections=["contraindications"]))
    assert [h.url for h in sr.search("Wirkstoffe", substances=["ibuprofen"], sections=["composition"])] == ["u2"]
    # re-parse drops stale index rows
    db.execute("UPDATE docs SET status='fetched' WHERE url='u1'")
    parse_fetched(db, tmp_path)
    assert db.execute("SELECT count(*) FROM embeddings").fetchone()[0] == len(
        db.execute("SELECT 1 FROM chunks WHERE url='u2'").fetchall())
    # withdrawn docs are not returned
    sync_manifest(db, [doc("u1")])
    sr.reload()
    assert all(h.url != "u2" for h in sr.search("Magengeschwür"))


def test_language_filter(tmp_path):
    from swissmed_rag.cli import parse_fetched
    from swissmed_rag.fetch import cache_path
    from swissmed_rag.index import index_parsed
    from swissmed_rag.search import Searcher
    db = connect(tmp_path / "s.sqlite")
    d_fr = doc("fr1"); d_fr.language = "fr"
    sync_manifest(db, [doc("de1"), d_fr])
    for u in ("de1", "fr1"):
        cache_path(tmp_path, u).write_text("<body><p>Interaktionen</p><p>Lithium und NSAR.</p></body>")
    db.execute("UPDATE docs SET status='fetched'")
    parse_fetched(db, tmp_path)
    index_parsed(db, _fake_embed)
    sr = Searcher(db, _fake_embed)
    assert {h.url for h in sr.search("Lithium")} == {"de1"}
    assert {h.url for h in sr.search("Lithium", languages=None)} == {"de1", "fr1"}


def test_fetch_404_is_missing_not_failed(tmp_path, monkeypatch):
    import requests

    from swissmed_rag import fetch

    calls = []

    class R:
        def __init__(self, code):
            self.status_code, self.content = code, b"<body></body>"

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(response=self)

    class S:
        def get(self, url, timeout):
            calls.append(url)
            return R({"gone": 404, "flaky": 503}.get(url, 200))

    monkeypatch.setattr(fetch.requests, "Session", S)
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    db = connect(tmp_path / "s.sqlite")
    sync_manifest(db, [doc("good"), doc("gone"), doc("flaky")])
    r = fetch.fetch_pending(db, tmp_path, delay=0)
    assert (r.ok, r.failed, r.missing) == (1, 1, ["gone"])
    assert calls.count("gone") == 1 and calls.count("flaky") == 3  # 404 not retried, 503 retried
    st = dict(db.execute("SELECT url, status FROM docs").fetchall())
    assert st == {"good": "fetched", "gone": "pending", "flaky": "pending"}
