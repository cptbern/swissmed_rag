"""Retrieve source-linked metabolism and transport evidence for multiple substances."""
import re
from dataclasses import replace

from .ask import _docs_for
from .lexicon import Lexicon, head_word, words

SECTIONS = ("pharmacokinetics", "interactions", "warnings", "properties", "dosage")

PATHWAYS = {
    "CYP3A": ("CYP3A", "CYP3A4", "CYP3A5", "P450 3A", "P4503A"),
    "CYP2D6": ("CYP2D6", "P450 2D6", "P4502D6"),
    "CYP2C19": ("CYP2C19", "P450 2C19", "P4502C19"),
    "CYP2C9": ("CYP2C9", "P450 2C9", "P4502C9"),
    "CYP2B6": ("CYP2B6", "P450 2B6", "P4502B6"),
    "CYP1A2": ("CYP1A2", "P450 1A2", "P4501A2"),
    "P-gp": ("P-gp", "P glycoprotein", "P-glycoprotein", "ABCB1"),
}
OTHER_TERMS = (
    "metabolis", "metabol", "eliminat", "ausscheid", "renal", "nier", "leber",
    "esteras", "glucuronid", "sulfat", "hydrolys", "transport", "bioverf",
    "absorption", "resorption", "distribution", "verteilung", "clearance",
)
RELATION = re.compile(
    r"\b(?:metabolis\w*|metabolised|metabolized|verstoffwechsel\w*|"
    r"transportiert|transported|substrat\w*)\b",
    re.I,
)
def _fts_query(terms):
    return " OR ".join(f'"{term}"*' for term in terms)


def _sentences(text):
    return [s.strip(" \t-•") for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip(" \t-•")]


def _pathway_relation(sentence, target_terms, pathway_terms):
    target = r"(?:" + "|".join(target_terms) + r")"
    pathway = r"(?:" + "|".join(
        re.escape(term).replace(r"3A", r"\s*3A").replace(r"2D", r"\s*2D").replace(r"2C", r"\s*2C").replace(r"2B", r"\s*2B").replace(r"1A", r"\s*1A")
        for term in pathway_terms
    ) + r")"
    text = sentence.lower()
    target_match = re.search(target, text, re.I)
    if not target_match:
        return False
    direct_enzyme_role = re.search(
        pathway
        + r".{0,120}?(?:für|in|for).{0,60}?"
        + r"(?:metabolis\w*|bildung|formation).{0,100}?"
        + r"(?:verantwortlich|involviert|beteiligt|responsible|involved)",
        text,
        re.I,
    )
    if direct_enzyme_role:
        target_near_pathway = re.search(
            target, text[max(0, direct_enzyme_role.start() - 180):direct_enzyme_role.end() + 180], re.I
        )
        if target_near_pathway and not re.search(
            r"\b(?:nicht|kein\w*|not)\b", text[direct_enzyme_role.start():direct_enzyme_role.end()], re.I
        ):
            return True
    tail = text[target_match.end(): target_match.end() + 180]
    pathway_then_metabolism = re.search(
        r"\b(?:wird|werden|is|are)\b.{0,100}?" + pathway
        + r".{0,35}?(?:metabolis\w*|verstoffwechsel\w*)",
        tail, re.I,
    )
    by_pathway = re.search(
        r"\b(?:durch|über|via|mittels|by|through)\b.{0,60}?" + pathway
        + r".{0,60}?(?:metabolis\w*|verstoffwechsel\w*)",
        tail, re.I,
    )
    process_by = re.search(
        r"\bmetabolis\w*\s+(?:erfolgt|geschieht|läuft)\b.{0,40}?(?:durch|über|via)\b.{0,40}?" + pathway,
        tail, re.I,
    )
    metabolism_then_pathway = re.search(
        r"\b(?:erfolgt|geschieht)\b.{0,60}?(?:metabolis\w*|metabolisierung)"
        + r".{0,45}?" + pathway,
        tail, re.I,
    )
    metabolism_match = pathway_then_metabolism or by_pathway or process_by or metabolism_then_pathway
    if metabolism_match and re.search(r"\b(?:nicht|kein\w*|not)\b", tail[:metabolism_match.end()], re.I):
        metabolism_match = None
    substrate = re.search(
        r"\b(?:ist\s+)?(?:ein(?:e|en|em)?\s+)?substrat\w*"
        r"(?:[\s-]+(?:der|des|von|for|of|transportproteine?|transportprotein))*"
        r"[\s-]{0,20}" + pathway,
        tail, re.I,
    )
    pathway_substrate = re.search(
        pathway + r"[- ]substrat\w*", tail, re.I,
    )
    if pathway_substrate and re.search(r"\b(?:und|and|et)\b", tail[:pathway_substrate.start()], re.I):
        pathway_substrate = None
    transported = re.search(
        r"\b(?:wird|werden|is|are)\b.{0,45}?(?:transportiert|transported)"
        r".{0,55}?" + pathway,
        tail, re.I,
    )
    relations = [m for m in (metabolism_match, substrate, pathway_substrate, transported) if m]
    return any(
        not re.search(r"\b(?:und|and|et)\b", tail[:match.start()], re.I)
        and not re.search(
            r"\b(?:ander\w*|other|autres?)\s+(?:arzneimittel\w*|medikament\w*|drugs?|medicines?)\b",
            tail[:match.start()], re.I,
        )
        for match in relations
    )


INTERACTION_SECTIONS = ("interactions", "contraindications", "warnings")
EXPOSURE = re.compile(r"exposition|plasma|konzentration|auc|cmax|spiegel|erhöh|erniedrig|exposure", re.I)


def _interaction_relation(sentence, target_terms, pathway_terms, section_key):
    """Pathway inhibitor/inducer statements about the drug (implies, but does not state, substrate)."""
    pathway = r"(?:" + "|".join(
        re.escape(t).replace(r"3A", r"\s*3A").replace(r"2D", r"\s*2D").replace(r"2C", r"\s*2C")
        .replace(r"2B", r"\s*2B").replace(r"1A", r"\s*1A") for t in pathway_terms) + r")"
    role = r"(?:inhibitor\w*|induktor\w*|hemmer\w*|inducer\w*|hemm\w*)"
    if not re.search(pathway + r"[\s-]*(?:und\s+\w+[\s-]+)?" + role + "|" + role + r"\s+(?:des|der|von|of)\s+" + pathway,
                     sentence, re.I):
        return False
    target = r"(?:" + "|".join(target_terms) + r")"
    m = re.search(target, sentence, re.I)
    if section_key == "contraindications":
        return True
    if not m or not EXPOSURE.search(sentence):
        return False
    tail = sentence[m.end(): m.end() + 70]
    return not re.search(r"\b(?:ist|is|hemm\w*|inhibit\w*|induz\w*)\b.{0,30}?" + pathway, tail, re.I)


PROCESS_START = re.compile(r"^(?:der|die|das)\s+(?:metabolismus|metabolisierung|abbau|verstoffwechselung)\b", re.I)


def _join_process_sentences(sentences):
    """'Der Metabolismus erfolgt durch CYP2D6.' has no subject; attach the preceding sentence naming the drug."""
    return [
        f"{sentences[i - 1]} {sentence}" if i and PROCESS_START.match(sentence) else sentence
        for i, sentence in enumerate(sentences)
    ]


def _evidence(db, urls, terms, limit, target_terms=(), pathway_relation=False, other_relation=False,
              sections=SECTIONS, interaction=False):
    if not urls:
        return []
    url_slots = ",".join("?" for _ in urls)
    section_slots = ",".join("?" for _ in sections)
    rows = db.execute(
        "SELECT c.url, d.description, c.section_title, c.text, "
        "(SELECT r.text FROM chunks r WHERE r.url=c.url AND r.section_key='revision_date' LIMIT 1), c.section_key "
        "FROM chunks_fts JOIN chunks c ON c.rowid=chunks_fts.rowid "
        "JOIN docs d ON d.url=c.url "
        f"WHERE chunks_fts MATCH ? AND c.url IN ({url_slots}) "
        f"AND c.section_key IN ({section_slots}) AND d.status!='withdrawn' "
        "ORDER BY bm25(chunks_fts) LIMIT ?",
        (_fts_query(terms), *urls, *sections, max(limit * 30, 60)),
    ).fetchall()
    found = []
    seen = set()
    for row in rows:
        snippets = _join_process_sentences(_sentences(row["text"])) if pathway_relation else _sentences(row["text"])
        if interaction:
            snippets = [x for x in snippets if _interaction_relation(x, target_terms, terms, row["section_key"])]
        elif target_terms:
            snippets = [
                sentence for sentence in snippets
                if any(re.search(term, sentence, re.I) for term in terms)
                and any(re.search(term, sentence, re.I) for term in target_terms)
            ]
        if pathway_relation:
            snippets = [s for s in snippets if _pathway_relation(s, target_terms, terms)]
        if other_relation:
            snippets = [s for s in snippets if RELATION.search(s)]
        for snippet in snippets:
            if snippet in seen:
                continue
            seen.add(snippet)
            found.append({
            "product": row["description"],
            "section": row["section_title"],
            "revision_date": row[4],
            "url": row["url"],
            "text": snippet,
            })
            if len(found) >= limit:
                return found
    return found


def _merge_name_variants(name, matches):
    """Merge indexed salt/form spellings that share the queried active-ingredient stem.

    Substances of a match that do not share the stem (e.g. the other ingredient of a combination
    product) are ignored; the query is ambiguous only if no substance matches the queried name.
    """
    query_tokens = words(name)
    if not query_tokens or not all(match.kind in {"substance", "brand"} for match in matches):
        return None

    brand_matches = [m for m in matches if m.kind == "brand"]
    if brand_matches and len(brand_matches) == len(matches):
        # A brand name: accept it if all its substances are salt/spelling variants of one ingredient.
        heads = {head_word(s)[:6] for m in brand_matches for s in m.substances}
        if len(heads) != 1:
            return None
        return replace(matches[0], query_term=name, kind="substance",
                       substances=sorted({s for m in brand_matches for s in m.substances}),
                       urls=sorted({u for m in brand_matches for u in m.urls}))

    def relevant(substance):
        head = head_word(substance)
        return bool(head) and any(head.startswith(t) or t.startswith(head) for t in query_tokens)

    substances = sorted({s for match in matches for s in match.substances if relevant(s)})
    if not substances:
        return None
    urls = sorted({url for match in matches if any(relevant(s) for s in match.substances) for url in match.urls})
    return replace(matches[0], query_term=name, kind="substance", substances=substances, urls=urls)


def profile(db, names, language="de", per_pathway=2):
    """Return retrieval evidence; absence means only that no matching excerpt was found."""
    lexicon = Lexicon(db)
    results = []
    for name in names:
        matches = lexicon.resolve(name)
        if not matches:
            results.append({"query": name, "status": "unresolved", "candidates": []})
            continue
        drug = _merge_name_variants(name, matches)
        if drug is None and len(matches) == 1 and matches[0].kind == "substance" and len(matches[0].substances) == 1:
            drug = matches[0]
        if drug is None:
            results.append({
                "query": name,
                "status": "ambiguous",
                "candidates": [s for drug in matches for s in drug.substances],
            })
            continue

        docs = _docs_for(db, drug, languages=(language,), max_docs=3)
        urls = [url for url, _ in docs]
        pathways = {}
        for pathway, terms in PATHWAYS.items():
            target_terms = list(dict.fromkeys(
                [re.escape(name)] + [re.escape(head_word(s)[:8]) for s in drug.substances if head_word(s)]
            ))
            evidence = _evidence(db, urls, terms, per_pathway, target_terms, pathway_relation=True)
            status = "supported" if evidence else "not_found"
            if not evidence:
                evidence = _evidence(db, urls, terms, per_pathway, target_terms,
                                     sections=INTERACTION_SECTIONS, interaction=True)
                if evidence:
                    status = "interaction_evidence"
            pathways[pathway] = {
                "status": status,
                "evidence": evidence,
            }
        other = _evidence(db, urls, OTHER_TERMS, per_pathway, target_terms, other_relation=True)
        results.append({
            "query": name,
            "status": "resolved" if docs else "no_documents",
            "substance": drug.substances[0],
            "product_documents": len(docs),
            "pathways": pathways,
            "other": {
                "status": "evidence_found" if other else "not_found",
                "evidence": other,
            },
        })
    return {
        "language": language,
        "sections": list(SECTIONS),
        "note": (
            "supported requires a sentence directly stating that the substance is metabolized by, "
            "transported by, or is a substrate of the pathway. Other mentions are excluded. "
            "interaction_evidence means only that pathway inhibitors/inducers are described as changing exposure "
            "or are contraindicated (implies, but does not state, a substrate role). "
            "not_found is not evidence of absence."
        ),
        "results": results,
    }


BASEL_COLUMNS = ("CYP1A2", "CYP2B6", "CYP2C9", "CYP2C19", "CYP2D6", "CYP3A", "P-gp")


def basel_table(result):
    """Render a profile() result as a markdown 'Basel cocktail' pathway table plus a source list."""
    sources = []

    def ref(ev):
        key = (ev["url"], ev["product"])
        if key not in sources:
            sources.append(key)
        return sources.index(key) + 1

    rows = ["| Wirkstoff | " + " | ".join(BASEL_COLUMNS) + " | Andere | Quellen |",
            "|" + "---|" * (len(BASEL_COLUMNS) + 3)]
    for r in result["results"]:
        if r["status"] != "resolved":
            rows.append(f"| {r['query']} | " + " | ".join("?" for _ in BASEL_COLUMNS)
                        + f" | {r['status']} | |")
            continue
        refs, cells = set(), []
        for col in BASEL_COLUMNS:
            p = r["pathways"][col]
            mark = {"supported": "X", "interaction_evidence": "(X)"}.get(p["status"], "")
            refs.update(ref(e) for e in p["evidence"])
            cells.append(mark)
        other = "; ".join(e["text"][:140].replace("|", "/") for e in r["other"]["evidence"][:1])
        refs.update(ref(e) for e in r["other"]["evidence"][:1])
        rows.append(f"| {r['substance']} | " + " | ".join(cells) + f" | {other} | "
                    + ", ".join(f"[{n}]" for n in sorted(refs)) + " |")
    legend = ("X = Fachinformation nennt den Wirkstoff ausdrücklich als Substrat/metabolisiert/transportiert; "
              "(X) = nur indirekt (Inhibitoren/Induktoren verändern die Exposition oder sind kontraindiziert); "
              "leer = in den indexierten Fachinformationen nicht gefunden (kein Beleg für Abwesenheit).")
    src = [f"[{i}] {product} – {url}" for i, (url, product) in enumerate(sources, 1)]
    return "\n".join(rows) + "\n\n" + legend + "\n\nQuellen:\n" + "\n".join(src)
