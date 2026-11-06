"""Load editable vocabularies shipped with the package."""
from functools import lru_cache
from pathlib import Path

import yaml

_DATA = Path(__file__).parent


@lru_cache(maxsize=None)
def load_yaml(name):
    with (_DATA / name).open(encoding="utf-8") as f:
        value = yaml.safe_load(f)
    if not isinstance(value, dict):
        raise ValueError(f"{name} must contain a YAML mapping")
    return value
