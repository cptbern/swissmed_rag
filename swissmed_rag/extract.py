"""Extract active substances and ATC codes from parsed SmPC sections."""
import re

_ACTIVE_START = {
    "wirkstoff", "wirkstoffe", "principeactif", "principesactifs",
    "principioattivo", "principiattivi",
}
_ACTIVE_PREFIX = re.compile(
    r"^(?:wirkstoffe?|principes?\s+actifs?|principi?\s+attivi?)\b\s*[:\-]?\s*(.*)$", re.I
)
_ACTIVE_END = (
    "hilfsstoff", "hilfsstoffe", "excipient", "excipients",
    "sostanzeausiliarie", "eccipiente", "eccipienti",
    "darreichungsform", "forme", "forma", "galenischeform",
)
_ATC = re.compile(r"\b[A-V]\d{2}[A-Z]{2}\d{2}\b")
_ATC_LABEL = re.compile(r"(ATC[- ]?Code|Code ATC|Codice ATC)", re.I)


def extract_substances(composition_text):
    """Lines between the 'Wirkstoffe' label and the excipients label, split on ',' / ';'.

    Parenthesised remarks are kept inside the name, e.g. 'Amoxicillinum (ut ...)'.
    """
    out, active = [], False
    for line in composition_text.splitlines():
        line = line.strip()
        if not line:
            continue
        label = re.sub(r"[\W_]+", "", line.casefold())
        start = _ACTIVE_PREFIX.match(line)
        if label in _ACTIVE_START or start:
            active = True
            line = start.group(1).strip() if start else ""
            if not line:
                continue
        if active and any(label.startswith(end) for end in _ACTIVE_END):
            break
        if active:
            depth, square_depth, cur = 0, 0, ""
            source = line.rstrip(" .")
            for i, ch in enumerate(source):
                depth += (ch == "(") - (ch == ")")
                square_depth += (ch == "[") - (ch == "]")
                follows_bracket = ch == "," and source[i + 1:].lstrip().startswith("[")
                if ch in ",;" and depth <= 0 and square_depth <= 0 and not follows_bracket:
                    out.append(cur.strip())
                    cur = ""
                else:
                    cur += ch
            out.append(cur.strip())
    return [s for s in out if s]


def extract_atc(properties_text):
    """ATC codes listed after the 'ATC-Code' label (first match region only)."""
    m = _ATC_LABEL.search(properties_text)
    if not m:
        return []
    return list(dict.fromkeys(_ATC.findall(properties_text[m.end(): m.end() + 120])))
