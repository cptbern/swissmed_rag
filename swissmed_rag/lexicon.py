"""Resolve drug names, brands and drug classes in a question to substances in the document base."""
import json
import re
import unicodedata
from dataclasses import dataclass, field

from .classes import CLASSES, SYNONYMS

# salt / generic words that must not identify a drug on their own
STOP = {
    "acidum", "natrii", "kalii", "calcii", "magnesii", "lithii", "zinci", "ferri", "ferrum", "aluminii",
    "hydrochloridum", "hydrochloride", "chloridum", "chloride", "carbonas", "carbonate", "sulfas", "sulfate",
    "phosphas", "citras", "besilas", "maleas", "tartras", "acetas", "oxidum", "aqua", "monohydricum",
    "dihydricum", "anhydricum", "mesilas", "succinas", "fumaras", "bromidum", "ut", "et", "cum", "pro", "und",
    "and", "oder", "mit", "bei", "die", "der", "das", "ist", "von", "the", "for", "with",
}


def fold(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def words(s):
    return re.findall(r"[a-z]{4,}", fold(s))


def same_word(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= 5 and (n >= min(len(a), len(b)) - 2 or n >= 10)


def head_word(substance):
    """The word that identifies a Latin substance name ('Lithii carbonas' -> 'lithii')."""
    base = re.sub(r"\(.*", "", substance)
    ws = words(base)
    for w in ws:
        if w not in STOP:
            return w
    return ws[0] if ws else ""


def text_stem(word):
    """Prefix used to find a substance mentioned in free text (any inflection / language)."""
    return word[: max(5, min(len(word) - 3, 10))]


@dataclass
class Drug:
    query_term: str
    substances: list  # canonical Latin names (distinct heads)
    kind: str = "substance"  # substance | brand | class
    class_name: str = ""
    patterns: list = field(default_factory=list)  # regex stems for finding it in text
    urls: list = field(default_factory=list)  # documents of this brand/substance (all languages)

    @property
    def label(self):
        return self.class_name or self.query_term


def _bounded(alias):
    return r"(?<![\w\-])" + re.escape(alias) + r"(?![\w])"


class Lexicon:
    def __init__(self, db):
        self.db = db
        self.subs = {}  # head word -> set of canonical names
        self.brands = {}  # normalised brand key -> set of substance names
        self.by_atc = {}  # atc code -> set of single-substance names
        self.brand_urls = {}  # brand key -> urls
        self.sub_urls = {}  # head word -> urls
        rows = db.execute(
            "SELECT d.description, m.substances, m.atc, d.url FROM doc_meta m JOIN docs d ON d.url=m.url "
            "WHERE d.status!='withdrawn'").fetchall()
        for desc, subs, atc, url in rows:
            subs, atc = json.loads(subs), json.loads(atc)
            for s in subs:
                h = head_word(s)
                if h:
                    self.sub_urls.setdefault(h, set()).add(url)
                    self.subs.setdefault(h, set()).add(re.sub(r"\s*\(.*", "", s).strip())
            key = " ".join(words(re.sub(r"[®™,].*", "", desc)))
            if key:
                self.brand_urls.setdefault(key, set()).add(url)
                self.brands.setdefault(key, set()).update(re.sub(r"\s*\(.*", "", s).strip() for s in subs)
            if len(subs) == 1:
                for a in atc:
                    self.by_atc.setdefault(a, set()).add(re.sub(r"\s*\(.*", "", subs[0]).strip())

    def class_members(self, class_name):
        out = set()
        for prefix in CLASSES[class_name]["atc"]:
            for atc, names in self.by_atc.items():
                if atc.startswith(prefix):
                    out |= names
        return sorted(out)

    def classes_of(self, names):
        """Classes a set of substances belongs to (labels often name the class, not the drug)."""
        out = set()
        for atc, ns in self.by_atc.items():
            if ns & set(names):
                for cname, c in CLASSES.items():
                    if any(atc.startswith(p) for p in c["atc"]):
                        out.add(cname)
        return sorted(out)

    def _drug_from_substances(self, term, names, kind, urls=()):
        heads = {head_word(n) for n in names}
        patterns = [text_stem(h) for h in sorted(heads) if h]
        for cname in self.classes_of(names):
            patterns += [_bounded(a) for a in CLASSES[cname]["aliases"]]
        return Drug(term, sorted(names), kind, patterns=patterns, urls=sorted(urls))

    def resolve(self, question):
        """Find classes, brands and substances mentioned in the question. Longest phrases first."""
        q = " " + " ".join(re.findall(r"[a-z0-9äöüéèàç\-]+", question.lower())) + " "
        found, taken = [], []

        def take(span):
            taken.append(span)

        # classes
        for cname, c in CLASSES.items():
            for alias in sorted(c["aliases"], key=len, reverse=True):
                m = re.search(r"(?<![\w\-])" + re.escape(alias) + r"(?![\w\-])", q)
                if m:
                    members = self.class_members(cname)
                    stems = [text_stem(head_word(n)) for n in members]
                    found.append(Drug(alias, members, "class", cname, patterns=[_bounded(a) for a in c["aliases"]] + stems))
                    take(m.span())
                    break
        qn = " " + " ".join(words(question)) + " "
        # brands: full phrase, longest first
        for key in sorted(self.brands, key=len, reverse=True):
            m = re.search(r"(?<![a-z])" + re.escape(key) + r"(?![a-z])", qn)
            if m and not any(key == f.query_term for f in found):
                found.append(self._drug_from_substances(key, self.brands[key], "brand", self.brand_urls[key]))
                qn = qn[:m.start()] + " " * (m.end() - m.start()) + qn[m.end():]
        # substances
        for tok in dict.fromkeys(words(question)):
            tok = words(SYNONYMS.get(tok, tok))[0] if SYNONYMS.get(tok) else tok
            if tok in STOP or tok not in qn:
                continue
            names, urls = set(), set()
            for h, ns in self.subs.items():
                if same_word(tok, h):
                    names |= ns
                    urls |= self.sub_urls[h]
            if names:
                found.append(self._drug_from_substances(tok, names, "substance", urls))
        # drop a substance hit that a brand/class already covers
        covered = set()
        for f in found:
            if f.kind in ("brand", "class"):
                covered |= {head_word(n) for n in f.substances}
        out = [f for f in found if f.kind != "substance" or not {head_word(n) for n in f.substances} <= covered]
        seen, uniq = set(), []
        for f in out:
            k = (f.kind, tuple(f.substances))
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        return uniq
