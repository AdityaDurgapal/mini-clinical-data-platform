"""Load the two reviewed tables: lab units (labs.toml) and drug names (drugs.toml)."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any


def _load(name: str) -> dict[str, Any]:
    return tomllib.loads((files("clinical") / name).read_text(encoding="utf-8"))


@cache
def lab_units() -> dict[str, str]:
    """Test code -> the unit it is stored in."""
    return {code: unit for unit, codes in _load("labs.toml")["units"].items() for code in codes}


@cache
def lab_rules() -> dict[str, list[dict[str, Any]]]:
    """The conversions (one line per unit and test), swapped labels and limits."""
    tables = _load("labs.toml")
    conversions = [
        {**rule, "from": unit, "test": test}
        for rule in tables["conversions"]
        for unit in rule["from"]
        for test in rule.get("tests", ["any"])
    ]
    return {"conversions": conversions, "swapped_labels": tables["swapped_labels"], "limits": tables["limits"]}


@cache
def product_ingredients() -> dict[str, set[str]]:
    """RxNorm product code -> ingredients it is known to contain, whatever the row calls it."""
    products: dict[str, set[str]] = {}
    for ingredient, codes in _load("drugs.toml")["products"].items():
        for code in codes:
            products.setdefault(code, set()).add(ingredient)
    return products


@cache
def drug_groups() -> dict[str, list[str]]:
    """A word for several ingredients, such as insulin."""
    groups: dict[str, list[str]] = _load("drugs.toml")["groups"]
    return groups


@dataclass(frozen=True)
class Drug:
    ingredients: tuple[str, ...]
    strength: str | None
    form: str | None
    from_brand: bool
    complete: bool  # False when some part of the name was not recognised


_STRENGTH = re.compile(r"\b\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)? ?(?:mg|mcg|unt|g)(?:/(?:ml|hr|actuat|mg|g))?\b")
_FORM = re.compile(
    r"\b(?:(?:extended|delayed) release )?(?:(?:oral|chewable|topical|vaginal|nasal|inhalation|inhalant|injectable|"
    r"prefilled|mucosal|metered dose|dry powder|transdermal|drug|intrauterine|pen) )?"
    r"(?:tablet|capsule|solution|suspension|injection|injector|syringe|inhaler|cream|ointment|spray|patch|system|"
    r"implant|ring|pack)\b"
)
# "A 5 MG / B 10 MG" and "Aaaa/Bbbb" separate ingredients; "MG/ML" does not.
_BETWEEN_INGREDIENTS = re.compile(r"\s/\s|(?<=[a-z]{4})/(?=[a-z]{4})")


@cache
def _drug_tables() -> tuple[re.Pattern[str], re.Pattern[str], dict[str, list[str]], dict[str, str]]:
    table = _load("drugs.toml")
    spellings = table["spellings"]
    return (
        _whole_words([*table["ingredients"], *spellings]),
        _whole_words(table["brands"]),
        table["brands"],
        spellings,
    )


def _whole_words(names: Any) -> re.Pattern[str]:
    """Longest first. "metforminx" and "non-metformin" must not match "metformin"."""
    return re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + r")(?![\w-])")


def read_drug_name(description: str) -> Drug:
    """Split a drug description into ingredients, strength and form."""
    ingredient, brand, brands, spellings = _drug_tables()
    text = " ".join(description.lower().split())
    strength = " / ".join(_STRENGTH.findall(text)) or None
    form = max(_FORM.findall(text), key=len, default=None)

    parts = _BETWEEN_INGREDIENTS.split(re.sub(r"\[[^\]]*\]", " ", text))
    found = [[spellings.get(name, name) for name in ingredient.findall(part)] for part in parts]
    names = tuple(sorted({name for part in found for name in part}))
    if names:
        return Drug(names, strength, form, from_brand=False, complete=all(found))
    match = brand.search(text)
    if match:
        return Drug(tuple(sorted(brands[match.group()])), strength, form, from_brand=True, complete=True)
    return Drug((), strength, form, from_brand=False, complete=False)
