"""Question answering: resolve drugs, gather evidence from the index, ask a local chat model."""
import itertools
import json
import re
from dataclasses import dataclass

import requests

from .lexicon import Lexicon, head_word
from .search import Searcher

CHAT_MODEL = "qwen3:30b-a3b"
OLLAMA = "http://localhost:11434"

SYSTEM = """Du bist ein Assistent für Arzneimittelsicherheit und beantwortest Fragen ausschliesslich anhand der \
nummerierten Auszüge aus Schweizer Fachinformationen (Swissmedic/AIPS), die dir gegeben werden.
Regeln:
- Verwende nur Informationen aus den Auszügen. Kein eigenes Wissen, keine Vermutungen.
- Belege jede Aussage mit der Nummer des Auszugs in eckigen Klammern, z.B. [2].
- Wenn die Auszüge keine Information enthalten, schreibe ausdrücklich: "In den vorliegenden Fachinformationen \
nicht gefunden." Fehlende Erwähnung ist kein Beweis für Sicherheit.
- Gib bei Häufigkeiten die Angabe aus dem Text wörtlich wieder (z.B. «Häufig (≥1/100, <1/10)»).
- Bei Interaktionen: beschreibe pro Wirkstoffpaar Art, Schweregrad/Empfehlung (z.B. Kontraindikation, Dosisanpassung, \
Monitoring) gemäss Text.
- Antworte in der Sprache der Frage. Sei knapp und strukturiert.
- Schliesse mit: «Informationsquelle sind die Fachinformationen; ersetzt keine klinische Beurteilung.»"""

INTENTS = [
    ("interaction", r"interag|interact|interakt|wechselwirk|zusammen|gleichzeitig|kombin|concomit|together|combin|ensemble|"
                    r"simultané|compatible|vertr[aä]g"),
    ("pregnancy", r"pregnan|schwanger|stillzeit|stillen|breastfe|lactat|grossesse|allaite|gravidanza|fertil|fruchtbar"),
    ("contraindication", r"contraindic|kontraindik|contre-indic|controindic"),
    ("adverse", r"adverse|nebenwirk|unerw[uü]nscht|effets? ind[ée]sirable|h[aä]ufig|frequen|auftreten|occur|bekannt|known"),
    ("mechanism", r"mechanism|wirkmechanismus|wirkungsmechanismus|wirkungsweise|mode of action|pharmakodynam|"
                  r"pharmacodynam|mécanisme|wie wirkt|how does .* work|klinische wirksamkeit|efficacy|studien"),
    ("pharmacokinetics", r"pharmakokinet|pharmacokinet|halbwertszeit|half-life|eliminat|metabolis|resorption|absorption|"
                         r"bioverf|bioavail|clearance|verteilung|distribution|abbau|cyp\s?\d|cytochrom|substrat|p-?gp|p-glyco|"
                         r"inhibitor|induktor|inducer|enzym|stoffwechsel|metabolit|glucuronid"),
    ("overdose", r"[uü]berdos|overdos|surdos|antidot|vergift"),
    ("dosage", r"dosier|dosis|dose\b|posolog|wie viel|how much|einnahme|anwendung bei|nierenin|leberin|renal impair"),
    ("driving", r"fahr|verkehrst|autofahren|maschinen|driving"),
    ("indication", r"indikation|indicat|anwendungsgebiet|wofür|wof[uü]r|angezeigt|zugelassen|approved for"),
    ("composition", r"hilfsstoff|excipient|zusammensetzung|composition|enth[aä]lt|contains|lactose|gluten|allergen"),
    ("preclinical", r"pr[aä]klinisch|preclinical|toxikolog|kanzerogen|mutagen|carcinogen"),
]
# None = no section restriction
INTENT_SECTIONS = {
    "pregnancy": ["pregnancy", "warnings", "contraindications"], "contraindication": ["contraindications", "warnings"],
    "adverse": ["adverse_effects", "warnings"], "interaction": ["interactions", "contraindications"],
    "mechanism": ["properties"], "pharmacokinetics": ["pharmacokinetics", "interactions", "warnings", "properties", "dosage"],
    "dosage": ["dosage", "warnings"], "overdose": ["overdose", "warnings"], "driving": ["driving"], "indication": ["indications", "properties"],
    "composition": ["composition", "dosage_form"], "preclinical": ["preclinical"],
}


@dataclass
class Evidence:
    n: int
    product: str
    section: str
    url: str
    text: str


def detect_intent(question):
    q = question.lower()
    for name, rx in INTENTS:
        if re.search(rx, q):
            return name
    return "general"


def _docs_for(db, drug, languages=("de",), max_docs=3):
    """URLs of (non-withdrawn) documents whose active substances match the drug; fewest ingredients first."""
    urls = {}
    if drug.urls:
        q = ",".join("?" * len(drug.urls))
        for url, desc, subs in db.execute(
                "SELECT d.url, d.description, m.substances FROM doc_meta m JOIN docs d ON d.url=m.url "
                f"WHERE d.url IN ({q}) AND d.status!='withdrawn' AND d.language IN ({','.join('?' * len(languages))})",
                (*drug.urls, *languages)):
            urls[url] = (len(json.loads(subs)), desc)
        return [(u, d) for u, (_, d) in sorted(urls.items(), key=lambda kv: kv[1][0])[:max_docs]]
    for name in drug.substances:
        for url, desc, subs in db.execute(
                "SELECT d.url, d.description, m.substances FROM doc_meta m JOIN docs d ON d.url=m.url "
                f"WHERE d.status!='withdrawn' AND d.language IN ({','.join('?' * len(languages))}) "
                "AND m.substances LIKE ?", (*languages, f'%{name}%')):
            urls[url] = (len(json.loads(subs)), desc)
    ranked = sorted(urls.items(), key=lambda kv: kv[1][0])
    return [(u, d) for u, (_, d) in ranked[:max_docs]]


def _mentions(text, drug):
    t = text.lower()
    return any(re.search(p, t) for p in drug.patterns)


def interaction_evidence(db, drugs, max_per_pair=4):
    """Pairwise: chunks in A's interaction/contraindication sections that mention B (and vice versa)."""
    ev, seen = [], set()
    notes = []
    for a, b in itertools.combinations(drugs, 2):
        for x, y in ((a, b), (b, a)):
            docs = _docs_for(db, x)
            if not docs:
                notes.append(f"Keine Fachinformation für {x.label} im Index.")
                continue
            found = 0
            for url, desc in docs:
                rows = db.execute(
                    "SELECT rowid, section_title, text FROM chunks WHERE url=? AND "
                    "section_key IN ('interactions','contraindications','warnings') ORDER BY idx", (url,)).fetchall()
                for rowid, title, text in rows:
                    if rowid in seen or not _mentions(text, y) or found >= max_per_pair:
                        continue
                    seen.add(rowid)
                    found += 1
                    ev.append((desc, title, url, text))
            if not found:
                notes.append(f"In den Fachinformationen zu {x.label} wird {y.label} nicht erwähnt.")
    return ev, notes


def _search(searcher, question, sections, k, languages, drug):
    kw = dict(k=k, languages=languages)
    if drug is not None:
        if drug.urls and len(drug.urls) <= 200:
            kw["urls"] = drug.urls
        else:
            kw["substances"] = sorted({head_word(n) for n in drug.substances if head_word(n)})
    hits = searcher.search(question, sections=sections, **kw)
    if not hits and sections:  # section not found in this document: fall back to the whole document
        hits = searcher.search(question, **kw)
    return hits


def search_evidence(searcher, question, drugs, sections, per_drug=4, languages=("de",)):
    ev, notes, seen = [], [], set()
    for d in drugs or [None]:
        hits = _search(searcher, question, sections, per_drug if d else 8, languages, d)
        if d is not None and not hits:
            notes.append(f"Keine Treffer für {d.label} im Index.")
        for h in hits:
            if h.chunk_id not in seen:
                seen.add(h.chunk_id)
                ev.append((h.description, h.section_title, h.url, h.text))
    return ev, notes


def build_prompt(question, resolved, evidence, notes):
    parts = [f"Frage: {question}", ""]
    if resolved:
        parts.append("Erkannte Wirkstoffe/Klassen: " + "; ".join(
            f"{d.label} → {', '.join(d.substances[:8])}" for d in resolved))
    for n in notes:
        parts.append(f"Hinweis: {n}")
    parts.append("\nAuszüge:")
    for e in evidence:
        parts.append(f"[{e.n}] {e.product} – {e.section}\n{e.text}\n")
    return "\n".join(parts)


def split_thinking(text):
    """Some models emit their reasoning despite think=false. Returns (answer, thinking)."""
    if "</think>" in text:
        thinking, _, answer = text.partition("</think>")
        return answer.strip(), re.sub(r"^<think>", "", thinking, flags=re.I).strip()
    return re.sub(r"<think>.*", "", text, flags=re.S).strip(), ""


def strip_thinking(text):
    """Kept for callers that only want the final answer."""
    return split_thinking(text)[0]


def ollama_chat(system, user, model=CHAT_MODEL, host=OLLAMA):
    """Returns (answer, thinking); thinking is '' when the model emitted none."""
    r = requests.post(f"{host}/api/chat", json={
        "model": model, "stream": False, "think": False,
        "options": {"temperature": 0, "num_ctx": 16384},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout=900)
    r.raise_for_status()
    return split_thinking(r.json()["message"]["content"])


def ask(db, question, chat=ollama_chat, embed=None, max_evidence=14):
    """Returns (answer, thinking, evidence list, resolved drugs, intent).

    `chat` may return either an answer string or an (answer, thinking) tuple;
    thinking is '' for a plain-string return or when the model emitted none.
    """
    lex = Lexicon(db)
    drugs = lex.resolve(question)
    intent = detect_intent(question)
    if intent == "interaction" and len(drugs) < 2:
        intent = "general"
    kw = {"embed": embed} if embed else {}
    if intent == "interaction":
        raw, notes = interaction_evidence(db, drugs)
    else:
        raw, notes = search_evidence(Searcher(db, **kw), question, drugs, INTENT_SECTIONS.get(intent))
    evidence = [Evidence(i, *r) for i, r in enumerate(raw[:max_evidence], 1)]
    if not evidence:
        return "In den vorliegenden Fachinformationen nicht gefunden.", "", [], drugs, intent
    result = chat(SYSTEM, build_prompt(question, drugs, evidence, notes))
    answer, thinking = result if isinstance(result, tuple) else (result, "")
    return answer, thinking, evidence, drugs, intent
