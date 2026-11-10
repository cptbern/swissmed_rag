import json

from swissmed_rag.ask import SYSTEM, ask, detect_intent
from swissmed_rag.lexicon import Lexicon, head_word, same_word
from swissmed_rag.manifest import Doc
from swissmed_rag.store import connect, sync_manifest


def add(db, url, name, subs, atc, interactions, lang="de"):
    d = Doc(url, None, "SmPC", "Human", lang, lang, name, "2025-01-01", "", "H", ["1"])
    sync_manifest(db, [d]) if not db.execute("SELECT 1 FROM docs").fetchone() else _more(db, d)
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)", (url, json.dumps(subs), json.dumps(atc)))
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", (url, 0, "interactions", "Interaktionen", interactions))
    db.commit()


def _more(db, d):
    db.execute("INSERT INTO docs(url,description,language,doc_type,status) VALUES(?,?,?,?,'indexed')",
               (d.url, d.description, d.language, d.doc_type))


def make(tmp_path):
    db = connect(tmp_path / "q.sqlite")
    add(db, "li", "Lithiofor®", ["Lithii carbonas"], ["N05AN01"], "NSAR erhöhen den Lithiumspiegel.")
    add(db, "ibu", "Brufen® 400", ["Ibuprofenum"], ["M01AE01"], "Lithium: Erhöhung der Lithium-Plasmaspiegel.")
    add(db, "asa", "Aspirin® Cardio 100", ["Acidum acetylsalicylicum"], ["B01AC06"],
        "Ibuprofen kann die thrombozytenaggregationshemmende Wirkung vermindern.")
    add(db, "sert", "Zoloft®", ["Sertralinum"], ["N06AB06"], "Serotonerge Substanzen: Serotoninsyndrom.")
    add(db, "ven", "Efexor®", ["Venlafaxinum"], ["N06AX16"], "SSRI: erhöhtes Risiko Serotoninsyndrom. Sertralin.")
    return db


def test_words():
    assert same_word("lithium", "lithii") and same_word("ibuprofen", "ibuprofenum")
    assert same_word("acetylsalicylsaure", "acetylsalicylicum")
    assert not same_word("acetylcystein", "acetylsalicylicum")
    assert head_word("Acidum acetylsalicylicum") == "acetylsalicylicum"
    assert head_word("Lithii carbonas") == "lithii"


def test_resolve(tmp_path):
    lex = Lexicon(make(tmp_path))
    r = lex.resolve("Do the following drugs interact: ibuprofen 400 mg bid, Aspirin cardio 100 mg qd, Lithium?")
    labels = {d.label: d.substances for d in r}
    assert labels["ibuprofen"] == ["Ibuprofenum"]
    assert labels["lithium"] == ["Lithii carbonas"]
    assert any("acetylsalicylicum" in s for ss in labels.values() for s in ss)
    cls = lex.resolve("Can SSRIs and SNRIs be taken concomitantly?")
    assert {d.class_name: d.substances for d in cls} == {"SSRI": ["Sertralinum"], "SNRI": ["Venlafaxinum"]}


def test_intent():
    assert detect_intent("Is XX safe in pregnancy?") == "pregnancy"
    assert detect_intent("Is nausea known to occur for NaCl?") == "adverse"
    assert detect_intent("Is XX contraindicated in YY?") == "contraindication"
    assert detect_intent("Do A and B interact?") == "interaction"


def test_ask_interaction(tmp_path):
    db = make(tmp_path)
    seen = {}
    ans, thinking, ev, drugs, intent = ask(
        db, "Interagieren ibuprofen, Aspirin cardio und Lithium?",
        chat=lambda s, u: (seen.update(system=s, prompt=u) or "ok"))
    assert intent == "interaction" and ans == "ok"
    assert seen["system"] == SYSTEM
    assert "Answer clinical and pharmacological questions conservatively" in seen["system"]
    products = {e.product for e in ev}
    assert {"Lithiofor®", "Brufen® 400", "Aspirin® Cardio 100"} <= products
    assert "Lithiumspiegel" in seen["prompt"]


def test_ask_class_interaction(tmp_path):
    db = make(tmp_path)
    ans, thinking, ev, drugs, intent = ask(db, "Can SSRIs and SNRIs be taken concomitantly?", chat=lambda s, u: "ok")
    # only Efexor's text names the other class; Zoloft's does not (reported as a note, not as evidence)
    assert intent == "interaction" and {e.product for e in ev} == {"Efexor®"}


def test_not_found_does_not_call_llm(tmp_path):
    db = make(tmp_path)

    def boom(s, u):
        raise AssertionError("LLM must not be called without evidence")

    ans, thinking, ev, _, _ = ask(db, "Interagieren Zoloft und Brufen?", chat=boom)
    assert ev == [] and "nicht gefunden" in ans


def test_strip_thinking():
    from swissmed_rag.ask import strip_thinking
    assert strip_thinking("Okay, let me think...\n</think>\n\nAntwort [1].") == "Antwort [1]."
    assert strip_thinking("<think>x</think>Antwort") == "Antwort"
    assert strip_thinking("Antwort") == "Antwort"


def test_split_thinking():
    from swissmed_rag.ask import split_thinking
    assert split_thinking("Okay, let me think...\n</think>\n\nAntwort [1].") == ("Antwort [1].", "Okay, let me think...")
    assert split_thinking("<think>x</think>Antwort") == ("Antwort", "x")
    assert split_thinking("Antwort") == ("Antwort", "")


def test_ask_surfaces_thinking(tmp_path):
    db = make(tmp_path)
    ans, thinking, ev, drugs, intent = ask(
        db, "Interagieren ibuprofen, Aspirin cardio und Lithium?",
        chat=lambda s, u: ("ok", "pondering..."))
    assert ans == "ok" and thinking == "pondering..."


def test_ask_no_thinking_when_chat_returns_plain_string(tmp_path):
    db = make(tmp_path)
    ans, thinking, ev, drugs, intent = ask(
        db, "Interagieren ibuprofen, Aspirin cardio und Lithium?", chat=lambda s, u: "ok")
    assert ans == "ok" and thinking == ""


def test_more_intents():
    from swissmed_rag.ask import detect_intent
    assert detect_intent("Wie ist der Wirkmechanismus von Litalir?") == "mechanism"
    assert detect_intent("What is the half-life of ibuprofen?") == "pharmacokinetics"
    assert detect_intent("Wie wird Litalir bei Niereninsuffizienz dosiert?") == "dosage"
    assert detect_intent("Was ist der Antidot bei Überdosierung?") == "overdose"
    assert detect_intent("Enthält Brufen Lactose?") == "composition"


def test_brand_filter_ignores_bad_substances(tmp_path):
    """A brand's documents are used even if its extracted 'substances' are wrong (e.g. excipients)."""
    from swissmed_rag.index import index_parsed  # noqa: F401
    db = make(tmp_path)
    add(db, "lit", "Litalir®", ["Lactose-Monohydrat", "Natrium"], ["L01XX05"], "x")
    db.execute("INSERT INTO chunks VALUES('lit',1,'properties','Eigenschaften/Wirkungen','Litalir: Hydroxycarbamid hemmt die Ribonukleotid-Reduktase.')")
    db.execute("INSERT INTO chunks VALUES('ibu',1,'properties','Eigenschaften/Wirkungen','Brufen: Ibuprofen hemmt die Cyclooxygenase. Litalir nicht.')")
    for r in db.execute("SELECT rowid, text FROM chunks").fetchall():
        db.execute("INSERT INTO chunks_fts(rowid, text) VALUES(?,?)", (r[0], r[1]))
    db.commit()
    seen = {}
    ans, thinking, ev, drugs, intent = ask(db, "Wie ist der Wirkmechanismus von Litalir?",
                                 chat=lambda s, u: seen.setdefault("p", u) and "ok", embed=lambda t: [[1.0] * 4 for _ in t])
    assert intent == "mechanism"
    assert {e.product for e in ev} == {"Litalir®"} and "Ribonukleotid" in seen["p"]


def test_metabolism_questions_search_beyond_pharmacokinetics():
    from swissmed_rag.ask import INTENT_SECTIONS, detect_intent
    assert detect_intent("Ist Amiodaron ein CYP3A-Substrat?") == "pharmacokinetics"
    assert {"interactions", "warnings"} <= set(INTENT_SECTIONS["pharmacokinetics"])


def test_substance_filter_stem():
    from swissmed_rag.search import _stem
    assert "amiodaroni hydrochloridum".startswith(_stem("amiodarone"))
    assert "lithii carbonas".startswith(_stem("lithium"))


def test_atc_filter_sql():
    from swissmed_rag.search import Searcher
    sql, params = Searcher._allowed_sql(None, None, None, ("de",), None, ["c01bd"])
    assert "m.atc LIKE ?" in sql and params[-1] == '%"C01BD%'


def test_profile_returns_pathway_evidence_with_source(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("amio", None, "SmPC", "Human", "de", "de", "Amiodaron", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("amio", json.dumps(["Amiodaroni hydrochloridum"]), json.dumps(["C01BD01"])))
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)",
               ("amio", 0, "interactions", "Interaktionen", "Amiodaron ist ein CYP3A4-Substrat."))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='amio'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)",
               (rowid, "Amiodaron ist ein CYP3A4-Substrat."))
    db.commit()

    result = profile(db, ["Amiodaron"])
    drug = result["results"][0]
    assert drug["status"] == "resolved"
    assert drug["pathways"]["CYP3A"]["status"] == "supported"
    evidence = drug["pathways"]["CYP3A"]["evidence"][0]
    assert evidence["section"] == "Interaktionen"
    assert evidence["url"] == "amio"
    assert "CYP3A4-Substrat" in evidence["text"]
    assert drug["pathways"]["CYP2D6"]["status"] == "not_found"
    assert "not evidence of absence" in result["note"]


def test_profile_reports_unresolved_name(tmp_path):
    from swissmed_rag.profile import profile
    result = profile(make(tmp_path), ["unknown drug"])
    assert result["results"] == [{"query": "unknown drug", "status": "unresolved", "candidates": []}]


def test_profile_merges_salt_spelling_variants(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    for url, substance in [
        ("amio-a", "Amiodaronhydrochlorid"),
        ("amio-b", "Amiodaroni hydrochloridum"),
    ]:
        _more(db, Doc(url, None, "SmPC", "Human", "de", "de", "Amiodaron", "2025-01-01", "", "H", [url]))
        db.execute("INSERT INTO doc_meta VALUES(?,?,?)", (url, json.dumps([substance]), json.dumps(["C01BD01"])))
    db.commit()
    result = profile(db, ["Amiodaron"])
    assert result["results"][0]["status"] == "resolved"
    assert result["results"][0]["product_documents"] == 2


def test_profile_does_not_count_other_drug_cyp_mentions_as_pathway_evidence(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("dab", None, "SmPC", "Human", "de", "de", "Dabigatran", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("dab", json.dumps(["Dabigatranetexilat"]), json.dumps(["B01AE07"])))
    text = ("In klinischen Studien zur Untersuchung von CYP3A4-, CYP2C9- und P-gp-Stoffwechselwegen "
            "wurde keine Veränderung der Pharmakokinetik von Amiodaron festgestellt.")
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("dab", 0, "interactions", "Interaktionen", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='dab'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    result = profile(db, ["Dabigatran"])
    assert result["results"][0]["pathways"]["CYP3A"]["status"] == "not_found"


def test_profile_ignores_pathway_inhibitors_without_metabolism_or_transport_claim(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("dab", None, "SmPC", "Human", "de", "de", "Dabigatran", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("dab", json.dumps(["Dabigatranetexilat"]), json.dumps(["B01AE07"])))
    text = ("Dabigatran wird durch CYP3A4-Inhibitoren beeinflusst. "
            "CYP3A4 wird auch bei anderen Arzneimitteln erwähnt.")
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("dab", 0, "interactions", "Interaktionen", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='dab'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    result = profile(db, ["Dabigatran"])
    assert result["results"][0]["pathways"]["CYP3A"]["status"] == "not_found"
    assert result["results"][0]["pathways"]["CYP3A"]["evidence"] == []


def test_profile_does_not_attribute_other_drugs_substrate_to_target(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("riva", None, "SmPC", "Human", "de", "de", "Rivaroxaban", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("riva", json.dumps(["Rivaroxaban"]), json.dumps(["B01AF01"])))
    text = ("Keine klinisch signifikanten pharmakokinetischen oder pharmakodynamischen Interaktionen "
            "wurden beobachtet bei gleichzeitiger Verabreichung von Rivaroxaban und Midazolam "
            "(CYP3A4-Substrat), Digoxin (P-gp-Substrat), Atorvastatin "
            "(Substrat von CYP3A4 und P-gp), Ranitidin.")
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("riva", 0, "interactions", "Interaktionen", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='riva'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    result = profile(db, ["Rivaroxaban"])
    pathways = result["results"][0]["pathways"]
    assert pathways["CYP3A"]["status"] == "not_found"
    assert pathways["P-gp"]["status"] == "not_found"


def test_profile_does_not_mark_target_as_substrate_from_other_substrates(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("amio", None, "SmPC", "Human", "de", "de", "Amiodaron", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("amio", json.dumps(["Amiodaronhydrochlorid"]), json.dumps(["C01BD01"])))
    text = ("In vivo belegen Daten Interaktionen zwischen Amiodaron und CYP 3A4, "
            "CYP 2C9, CYP 2D6, den P-gp-Substraten und OCT2.")
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("amio", 0, "pharmacokinetics", "Pharmakokinetik", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='amio'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    result = profile(db, ["Amiodaron"])
    assert result["results"][0]["pathways"]["P-gp"]["status"] == "not_found"


def test_profile_does_not_mark_explicitly_negated_metabolism_as_supported():
    from swissmed_rag.profile import PATHWAYS, _pathway_relation
    pathways = PATHWAYS["CYP3A"]
    assert not _pathway_relation(
        "Dabigatran wird nicht über CYP3A4 metabolisiert.", ["dabigatran"], pathways
    )


def test_profile_does_not_confuse_enzyme_inhibition_with_target_metabolism():
    from swissmed_rag.profile import PATHWAYS, _pathway_relation
    sentence = (
        "Aufgrund seiner hemmenden Wirkung auf CYP3A4 kann Amiodaron die Pharmakokinetik "
        "anderer Arzneimittel beeinflussen, die über CYP3A4 metabolisiert werden."
    )
    assert not _pathway_relation(sentence, ["amiodaron"], PATHWAYS["CYP3A"])


def _dab(tmp_path, section, title, text):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("dab", None, "SmPC", "Human", "de", "de", "Dabigatran", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("dab", json.dumps(["Dabigatranetexilat"]), json.dumps(["B01AE07"])))
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("dab", 0, section, title, text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='dab'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    return profile(db, ["Dabigatran"])["results"][0]["pathways"]


def test_profile_reports_inhibitor_interaction_evidence_for_pgp(tmp_path):
    p = _dab(tmp_path, "interactions", "Interaktionen",
             "Die gleichzeitige Behandlung von Dabigatran mit P-gp-Inhibitoren führt zur Erhöhung der Exposition von Dabigatran.")
    assert p["P-gp"]["status"] == "interaction_evidence"
    assert p["CYP3A"]["status"] == "not_found"


def test_profile_reports_contraindicated_inhibitors(tmp_path):
    p = _dab(tmp_path, "contraindications", "Kontraindikationen",
             "Komedikation mit P-gp Inhibitoren wie Chinidin, Ritonavir und Ciclosporin.")
    assert p["P-gp"]["status"] == "interaction_evidence"


def test_profile_new_cyp_pathways(tmp_path):
    p = _dab(tmp_path, "pharmacokinetics", "Pharmakokinetik",
             "Dabigatran wird durch CYP2C9 und CYP1A2 sowie CYP2B6 metabolisiert.")
    assert {k: p[k]["status"] for k in ("CYP2C9", "CYP1A2", "CYP2B6")} == {k: "supported" for k in ("CYP2C9", "CYP1A2", "CYP2B6")}


def test_profile_drug_as_inhibitor_is_not_interaction_evidence(tmp_path):
    p = _dab(tmp_path, "interactions", "Interaktionen",
             "Dabigatran ist ein P-gp-Inhibitor und führt zur Erhöhung der Exposition von Digoxin.")
    assert p["P-gp"]["status"] == "not_found"


def test_basel_table_renders_marks_and_sources(tmp_path):
    from swissmed_rag.profile import basel_table, profile
    db = make(tmp_path)
    _more(db, Doc("dab", None, "SmPC", "Human", "de", "de", "Dabigatran", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("dab", json.dumps(["Dabigatranetexilat"]), json.dumps(["B01AE07"])))
    text = "Dabigatran wird durch CYP2C9 metabolisiert."
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("dab", 0, "pharmacokinetics", "Pharmakokinetik", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='dab'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    out = basel_table(profile(db, ["Dabigatran", "Unbekanntium"]))
    assert "| CYP2C9 |" in out.splitlines()[0]
    assert "| X |" in out and "[1]" in out and "Quellen:" in out and "dab" in out
    assert "Unbekanntium" in out


def test_profile_resolves_despite_unrelated_substance_in_matching_product(tmp_path):
    from swissmed_rag.profile import profile
    db = make(tmp_path)
    _more(db, Doc("tra", None, "SmPC", "Human", "de", "de", "Trittico retard", "2025-01-01", "", "H", ["2"]))
    _more(db, Doc("tra2", None, "SmPC", "Human", "de", "de", "Trazodon Combo", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)", ("tra", json.dumps(["Trazodoni hydrochloridum"]), json.dumps(["N06AX05"])))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)",
               ("tra2", json.dumps(["Trazodonhydrochlorid", "Mannitolum"]), json.dumps(["N06AX05"])))
    text = ("In vitro-Studien mit humanen hepatischen Mikrosomen zeigen, dass Trazodon hauptsächlich "
            "durch Cytochrom P4503A4 (CYP3A4) zu m-Chlorophenyl-Piperazin metabolisiert wird.")
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("tra", 0, "pharmacokinetics", "Pharmakokinetik", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='tra'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    r = profile(db, ["Trazodon"])["results"][0]
    assert r["status"] == "resolved"
    assert r["pathways"]["CYP3A"]["status"] == "supported"


def _brand_db(tmp_path, substances):
    db = make(tmp_path)
    _more(db, Doc("tra", None, "SmPC", "Human", "de", "de", "Trittico®", "2025-01-01", "", "H", ["2"]))
    db.execute("INSERT INTO doc_meta VALUES(?,?,?)", ("tra", json.dumps(substances), json.dumps(["N06AX05"])))
    text = "Trazodon wird hauptsächlich durch CYP3A4 metabolisiert."
    db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", ("tra", 0, "pharmacokinetics", "Pharmakokinetik", text))
    rowid = db.execute("SELECT rowid FROM chunks WHERE url='tra'").fetchone()[0]
    db.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (rowid, text))
    db.commit()
    return db


def test_profile_resolves_brand_name_to_its_single_substance(tmp_path):
    from swissmed_rag.profile import profile
    r = profile(_brand_db(tmp_path, ["Trazodoni hydrochloridum"]), ["Trittico"])["results"][0]
    assert r["status"] == "resolved"
    assert r["pathways"]["CYP3A"]["status"] == "supported"


def test_profile_brand_with_two_ingredients_stays_ambiguous(tmp_path):
    from swissmed_rag.profile import profile
    r = profile(_brand_db(tmp_path, ["Trazodoni hydrochloridum", "Mannitolum"]), ["Trittico"])["results"][0]
    assert r["status"] == "ambiguous"


def test_profile_pathway_in_following_process_sentence_and_p450_spelling(tmp_path):
    p = _dab(tmp_path, "pharmacokinetics", "Pharmakokinetik",
             "Dabigatran wird wie alle Antidepressiva vorwiegend in der Leber metabolisiert (First-pass-Effekt). "
             "Der Metabolismus erfolgt durch Cytochrom P450 2D6.")
    assert p["CYP2D6"]["status"] == "supported"
    assert p["CYP3A"]["status"] == "not_found"


def test_profile_process_sentence_without_drug_in_previous_sentence_is_ignored(tmp_path):
    p = _dab(tmp_path, "pharmacokinetics", "Pharmakokinetik",
             "Midazolam wird in der Leber abgebaut. Der Metabolismus erfolgt durch Cytochrom P450 2D6.")
    assert p["CYP2D6"]["status"] == "not_found"


def test_profile_recognizes_enzyme_responsible_for_target_metabolism():
    from swissmed_rag.profile import PATHWAYS, _pathway_relation
    sentence = (
        "In-vitro-Untersuchungen haben gezeigt, dass hauptsächlich CYP3A4 für den "
        "Cytochrom-P450-abhängigen Metabolismus von Quetiapin verantwortlich ist."
    )
    assert _pathway_relation(sentence, ["quetiapin"], PATHWAYS["CYP3A"])


def test_profile_recognizes_enzymes_involved_in_target_metabolite_formation():
    from swissmed_rag.profile import PATHWAYS, _pathway_relation
    sentence = (
        "In-vitro-Studien mit humanen Lebermikrosomen ergaben Hinweise darauf, dass die "
        "Cytochrom-P450-Enzyme CYP2D6 und CYP1A2 in die Bildung des 8-hydroxy-Metaboliten "
        "von Mirtazapin involviert sind, während das Enzym CYP3A4 für die Bildung der "
        "N-Demethyl- und N-Oxid-Metaboliten verantwortlich ist."
    )
    assert _pathway_relation(sentence, ["mirtazapin"], PATHWAYS["CYP2D6"])
    assert _pathway_relation(sentence, ["mirtazapin"], PATHWAYS["CYP1A2"])
    assert _pathway_relation(sentence, ["mirtazapin"], PATHWAYS["CYP3A"])
