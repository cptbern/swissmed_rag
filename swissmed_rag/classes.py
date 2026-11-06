"""Drug-class ATC prefixes and localized aliases, configured in drug_classes.yaml."""
from .vocabulary import load_yaml


_CLASS_DATA = load_yaml("drug_classes.yaml")
CLASSES = {
    name: {
        "atc": config["atc"],
        "aliases": [alias.lower() for aliases in config["aliases"].values() for alias in aliases],
        "aliases_by_language": {k: [a.lower() for a in v] for k, v in config["aliases"].items()},
    }
    for name, config in _CLASS_DATA.items()
}

# Backwards-compatible name; substance/brand synonyms live in YAML as well.
SYNONYMS = load_yaml("drug_synonyms.yaml")["synonyms"]
