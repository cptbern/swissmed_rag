"""Conservative extraction of frequency-bearing rows from SmPC section 4.8."""
from dataclasses import dataclass
import re
import unicodedata

from .vocabulary import load_yaml


_PV = load_yaml("pv_terms.yaml")
FREQUENCIES = _PV["frequencies"]
REACTION_SYNONYMS = _PV["reaction_synonyms"]


def _fold(text):
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip()


def _frequency_patterns():
    result = []
    for canonical, config in FREQUENCIES.items():
        for language, labels in config["labels"].items():
            for label in labels:
                # Match labels independent of case/accents and permit whitespace
                # differences, but require word boundaries to avoid substrings.
                phrase = r"\s+".join(re.escape(part) for part in _fold(label).split())
                result.append((canonical, label, re.compile(r"(?<!\w)" + phrase + r"(?!\w)", re.I)))
    return sorted(result, key=lambda x: len(x[1]), reverse=True)


_FREQUENCY_PATTERNS = _frequency_patterns()
_DEFINITION = re.compile(r"[\(\[]\s*([^)\]]*(?:/|%|<|>|≤|≥)[^)\]]*)[\)\]]")


@dataclass(frozen=True)
class AdverseEvent:
    reaction_text: str
    frequency: str | None
    frequency_label: str | None
    definition: str | None
    source_text: str
    matched_terms: tuple[str, ...] = ()
    ambiguous_frequency: bool = False


def detect_frequency(text):
    """Return canonical category, source label, definition, ambiguity flag."""
    matches = []
    folded = _fold(text)
    for canonical, source_label, rx in _FREQUENCY_PATTERNS:
        for match in rx.finditer(folded):
            matches.append((match.start(), match.end(), canonical, source_label))
    # Remove nested/overlapping matches; longest category labels were added first.
    selected = []
    for match in sorted(matches, key=lambda m: (m[0], -(m[1] - m[0]))):
        if not any(match[0] < prior[1] and prior[0] < match[1] for prior in selected):
            selected.append(match)
    categories = {m[2] for m in selected}
    if not selected:
        return None, None, None, False
    if len(categories) != 1:
        return None, " / ".join(m[3] for m in selected), None, True
    first = selected[0]
    original = text
    # Recover source spelling/case from original text using a length-tolerant search.
    # The canonical label is retained if accent/spacing normalization changed it.
    label = first[3]
    loc = _find_label(original, label)
    definition = None
    if loc:
        tail = original[loc[1]:]
        d = _DEFINITION.search(tail[:100])
        definition = d.group(1).strip() if d else None
    return first[2], label, definition, False


def _find_label(text, label):
    """Find a source label after accent/case folding while preserving source offsets."""
    # Typical labels are ASCII/Latin and short; locate by testing source substrings.
    target = _fold(label)
    for start in range(len(text)):
        for end in range(start + 1, min(len(text), start + len(label) + 10) + 1):
            if _fold(text[start:end]) == target:
                return start, end
    return None


def match_reaction_terms(text):
    """Map known multilingual reaction aliases in text to canonical vocabulary keys."""
    folded = f" {_fold(text)} "
    found = []
    for canonical, languages in REACTION_SYNONYMS.items():
        aliases = [alias for values in languages.values() for alias in values]
        for alias in sorted(aliases, key=len, reverse=True):
            needle = f" {_fold(alias)} "
            if needle in folded:
                found.append(canonical)
                break
    return tuple(found)


def reaction_aliases(canonical):
    """All editable multilingual aliases for a canonical reaction term."""
    languages = REACTION_SYNONYMS.get(canonical, {})
    return {lang: list(aliases) for lang, aliases in languages.items()}


def _record(reaction, source, freq, label, definition, ambiguous):
    reaction = reaction.strip(" \t|;,.")
    if not reaction:
        return None
    return AdverseEvent(reaction, freq, label, definition, source.strip(),
                        match_reaction_terms(reaction), ambiguous)


def extract_adverse_events(text):
    """Extract row/paragraph records; infer shared frequency only across adjacent table rows.

    A record's reaction text stays verbatim at cell/paragraph granularity. This
    avoids guessing where medically meaningful reaction names begin/end.
    """
    records = []
    current_table_frequency = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            current_table_frequency = None
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            detected = detect_frequency(line)
            freq, label, definition, ambiguous = detected
            frequency_cells = [i for i, cell in enumerate(cells) if detect_frequency(cell)[0] or detect_frequency(cell)[3]]
            reaction_cells = [cell for i, cell in enumerate(cells) if i not in frequency_cells and cell]
            if ambiguous:
                current_table_frequency = None
            elif freq:
                current_table_frequency = (freq, label, definition)
            elif frequency_cells and len(reaction_cells) == 0:
                # An explicit table heading such as a row containing only "Häufig".
                current_table_frequency = detected if detected[0] else None
                continue
            if not reaction_cells or all(_fold(c) in {"systemorganklasse", "organklasse", "adverse reaction", "unerwunschte wirkung"} for c in reaction_cells):
                continue
            if freq:
                use_freq, use_label, use_definition = freq, label, definition
            elif current_table_frequency:
                use_freq, use_label, use_definition = current_table_frequency
            else:
                use_freq, use_label, use_definition = None, None, None
            record = _record(" | ".join(reaction_cells), line, use_freq, use_label, use_definition, ambiguous)
            if record:
                records.append(record)
            continue

        current_table_frequency = None
        freq, label, definition, ambiguous = detect_frequency(line)
        if label:
            # Remove the frequency wording and its optional numeric definition
            # from this paragraph, leaving only the reaction text.
            loc = _find_label(line, label)
            reaction = line
            if loc:
                reaction = line[:loc[0]] + line[loc[1]:]
                d = _DEFINITION.search(reaction)
                if d:
                    reaction = reaction[:d.start()] + reaction[d.end():]
            record = _record(reaction, line, freq, label, definition, ambiguous)
        else:
            record = _record(line, line, None, None, None, False)
        if record:
            records.append(record)
    return records
