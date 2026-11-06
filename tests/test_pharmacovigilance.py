import json

from swissmed_rag.cli import extract_pv
from swissmed_rag.classes import CLASSES, SYNONYMS
from swissmed_rag.pharmacovigilance import (
    detect_frequency,
    extract_adverse_events,
    match_reaction_terms,
)
from swissmed_rag.manifest import Doc
from swissmed_rag.store import connect, sync_manifest


def test_frequency_categories_and_definitions_are_preserved():
    cases = [
        ("Sehr häufig (≥1/10)", "very_common", "≥1/10"),
        ("Häufig (≥1/100, <1/10)", "common", "≥1/100, <1/10"),
        ("Peu fréquent (≥1/1'000, <1/100)", "uncommon", "≥1/1'000, <1/100"),
        ("Frequenza non nota", "not_known", None),
    ]
    for text, expected, definition in cases:
        category, label, actual_definition, ambiguous = detect_frequency(text)
        assert category == expected and label
        assert actual_definition == definition and not ambiguous


def test_table_rows_and_shared_frequency_header():
    text = """| Häufig (≥1/100, <1/10) | |
| Übelkeit | Erbrechen |
| Kopfschmerzen | Schwindel |
"""
    records = extract_adverse_events(text)
    assert len(records) == 2
    assert all(r.frequency == "common" for r in records)
    assert all(r.definition == "≥1/100, <1/10" for r in records)
    assert records[0].matched_terms == ("nausea", "vomiting")
    assert records[1].matched_terms == ("headache", "dizziness")


def test_frequency_and_reaction_in_same_table_row():
    records = extract_adverse_events(
        "| Häufig (≥1/100, <1/10) | Übelkeit | Erbrechen |\n"
        "| Häufigkeit nicht bekannt | Ausschlag |"
    )
    assert [(r.frequency, r.reaction_text) for r in records] == [
        ("common", "Übelkeit | Erbrechen"),
        ("not_known", "Ausschlag"),
    ]


def test_text_record_and_non_known_frequency():
    records = extract_adverse_events("Häufigkeit nicht bekannt: Übelkeit und Erbrechen.")
    assert len(records) == 1
    assert records[0].frequency == "not_known"
    assert records[0].matched_terms == ("nausea", "vomiting")


def test_conflicting_frequency_row_is_not_assigned():
    records = extract_adverse_events("| Häufig | Selten | Übelkeit |")
    assert len(records) == 1
    assert records[0].frequency is None and records[0].ambiguous_frequency


def test_reaction_synonyms_are_loaded_from_yaml():
    assert match_reaction_terms("nausées") == ("nausea",)
    assert match_reaction_terms("vertigo") == ("dizziness",)
    assert match_reaction_terms("nauseous") == ()


def test_class_alias_translations_and_drug_synonyms_from_yaml():
    assert "N06AB" in CLASSES["SSRI"]["atc"]
    assert "inhibiteurs sélectifs de la recapture de la sérotonine" in CLASSES["SSRI"]["aliases"]
    assert "anti-inflammatoires non stéroïdiens" in CLASSES["NSAID"]["aliases"]
    assert SYNONYMS["aspirin"] == "acetylsalicylicum"


def test_extract_pv_command_is_idempotent(tmp_path):
    db = connect(tmp_path / "pv.sqlite")
    d = Doc("u", None, "SmPC", "Human", "de", "de", "Example", "2025-01-01", "", "H", ["1"])
    sync_manifest(db, [d])
    db.execute(
        "INSERT INTO chunks VALUES(?,?,?,?,?)",
        ("u", 0, "adverse_effects", "Unerwünschte Wirkungen",
         "| Häufig (≥1/100, <1/10) | Übelkeit |"),
    )
    db.commit()
    result = extract_pv(db)
    assert result == {"documents": 1, "records": 1, "frequencies": 1, "ambiguous": 0}
    row = db.execute(
        "SELECT reaction_text,matched_terms,frequency,frequency_definition FROM pv_events"
    ).fetchone()
    assert row["reaction_text"] == "Übelkeit"
    assert json.loads(row["matched_terms"]) == ["nausea"]
    assert row["frequency"] == "common"
    assert row["frequency_definition"] == "≥1/100, <1/10"
    assert extract_pv(db) == result
    assert db.execute("SELECT count(*) FROM pv_events").fetchone()[0] == 1
