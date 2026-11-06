"""SmPC HTML -> sections -> chunks.

ASSUMPTION: the HTML layout has not been verified (no network access when this
was written). Headings are detected by text (numbered "4.5 ..." or known
German/French/Italian titles) rather than by tag, so it is tolerant of markup.
Verified on one French SmPC; run `python -m swissmed_rag.cli inspect <file>` on more samples and tune
SECTION_PATTERNS / heading detection.
"""
import re
import warnings
from dataclasses import dataclass

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

# some documents start with an <?xml ...?> declaration; html.parser handles them fine
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# canonical key -> regex that must match a WHOLE heading paragraph (de / fr / it).
# Swiss SmPC top-level headings are plain unnumbered paragraphs; sub-headings
# (e.g. "Posologie usuelle") must not match, hence full-match only.
SECTION_PATTERNS = {
    "composition": r"zusammensetzung|composition|composizione",
    "dosage_form": r"(?:galenische form|darreichungsform) und wirkstoffmenge pro einheit|forme (?:galénique|pharmaceutique) et quantité de principe actif par unité|forma farmaceutica e quantità di principio attivo per unità",
    "indications": r"indikationen/anwendungsmöglichkeiten|indications/possibilités d.emploi|indicazioni/possibilità d.impiego",
    "dosage": r"dosierung/anwendung|posologie/mode d.emploi|posologia/impiego",
    "contraindications": r"kontraindikationen|contre-indications|controindicazioni",
    "warnings": r"warnhinweise und vorsichtsmassnahmen|mises en garde et précautions|avvertenze e misure precauzionali",
    "interactions": r"interaktionen|interactions|interazioni",
    "pregnancy": r"schwangerschaft,? stillzeit|schwangerschaft/stillzeit|grossesse,? allaitement|grossesse/allaitement|gravidanza,? allattamento|gravidanza/allattamento",
    "driving": r"wirkung auf die fahrtüchtigkeit und auf das bedienen von maschinen|effet sur l.aptitude à la conduite et l.utilisation de machines|effetti sulla capacità di condurre veicoli e sull.uso di macchine",
    "adverse_effects": r"unerwünschte wirkungen|effets indésirables|effetti indesiderati",
    "overdose": r"überdosierung|surdosage|sovradosaggio",
    "properties": r"eigenschaften/wirkungen|propriétés/effets|proprietà/effetti",
    "pharmacokinetics": r"pharmakokinetik|pharmacocinétique|farmacocinetica",
    "preclinical": r"präklinische daten|données précliniques|dati preclinici",
    "other_notes": r"sonstige hinweise|remarques particulières|altre indicazioni",
    "authorisation_no": r"zulassungsnummer|numéro d.autorisation|numero d.omologazione",
    "packs": r"packungen|présentation|confezioni",
    "holder": r"zulassungsinhaberin|titulaire de l.autorisation|titolare dell.omologazione",
    "revision_date": r"stand der information|mise à jour de l.information|stato dell.informazione",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in SECTION_PATTERNS.items()}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


@dataclass
class Section:
    key: str  # canonical key or "other"
    title: str
    text: str


@dataclass
class Chunk:
    section_key: str
    section_title: str
    text: str


def _norm(s):
    return re.sub(r"\s+", " ", s).strip()


def classify(title):
    t = _norm(title).lower().replace("’", "'").rstrip(" .:")
    t = re.sub(r"^[-•·]+\s*", "", t)
    t = re.sub(r"\s*/\s*", "/", t)  # headings split over spans give "A/ B"
    t = re.sub(r"^\d{1,2}(\.\d{1,2})*\.?\s+", "", t)
    for key, rx in _COMPILED.items():
        if rx.fullmatch(t):
            return key
    return "other"


def _table_md(table):
    rows = []
    for tr in table.find_all("tr"):
        cells = [_norm(c.get_text(" ")) for c in tr.find_all(["td", "th"])]
        if any(cells):
            rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


def _is_heading(el):
    if el.name in _HEADING_TAGS:
        return True
    if el.name in {"p", "div"}:
        txt = _norm(el.get_text(" "))
        return len(txt) < 120 and classify(txt) != "other"
    return False


def parse_sections(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style"]):
        t.decompose()
    body = soup.body or soup
    for table in body.find_all("table"):
        pre = soup.new_tag("pre")
        pre.string = _table_md(table)
        table.replace_with(pre)
    sections, cur = [], Section("preamble", "", "")
    for el in body.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div", "pre"], recursive=True):
        if el.name == "div" and el.find(["p", "li", "div", "h1", "h2", "h3", "h4"]):
            continue  # only leaf blocks
        if el.name == "pre":  # table rows keep their line breaks
            if el.string:
                cur.text += el.string + "\n"
            continue
        txt = _norm(el.get_text(" "))
        if not txt:
            continue
        if _is_heading(el):
            sections.append(cur)
            cur = Section(classify(txt), txt, "")
        else:
            cur.text += txt + "\n"
    sections.append(cur)
    return [s for s in sections if s.text.strip()]


def chunk_sections(sections, max_chars=2000):
    """Split sections at paragraph boundaries into chunks of <= max_chars."""
    chunks = []
    for s in sections:
        buf = ""
        for para in s.text.split("\n"):
            if buf and len(buf) + len(para) > max_chars:
                chunks.append(Chunk(s.key, s.title, buf.strip()))
                buf = ""
            buf += para + "\n"
        if buf.strip():
            chunks.append(Chunk(s.key, s.title, buf.strip()))
    return chunks
