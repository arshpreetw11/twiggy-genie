"""Allergen vocabulary: maps what people say to what the menu data records."""

import re
from collections.abc import Iterable

# The seven tags used in the dataset, plus fish. The dataset has no fish tag even though it
# sells Fish Fry, so fish is detected from the dish name (see NAME_HINTS).
KNOWN = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut", "fish")

ALIASES: dict[str, tuple[str, ...]] = {
    **{k: (k,) for k in KNOWN},
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "doodh": ("dairy",),
    "wheat": ("gluten",),
    "maida": ("gluten",),
    "groundnut": ("peanut",),
    "moongfali": ("peanut",),
    "mungfali": ("peanut",),
    "tree nut": ("tree_nut",),
    "treenut": ("tree_nut",),
    "cashew": ("tree_nut",),
    "kaju": ("tree_nut",),
    "almond": ("tree_nut",),
    "badam": ("tree_nut",),
    "walnut": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "nut": ("peanut", "tree_nut"),
    "prawn": ("shellfish",),
    "shrimp": ("shellfish",),
    "crab": ("shellfish",),
    "lobster": ("shellfish",),
    "crustacean": ("shellfish",),
    "seafood": ("shellfish", "fish"),
    "soya": ("soy",),
    "soybean": ("soy",),
    "anda": ("egg",),
    "machli": ("fish",),
}

NAME_HINTS = {"fish": re.compile(r"\bfish\b", re.IGNORECASE)}


def _singular(term: str) -> str:
    return term[:-1] if term.endswith("s") and not term.endswith("ss") else term


def normalize(terms: Iterable[str]) -> list[str]:
    """Canonical tags, sorted. Unknown terms are kept so they are never silently dropped."""
    out: set[str] = set()
    for raw in terms:
        term = re.sub(r"[\s_\-]+", " ", raw.strip().lower())
        term = re.sub(r" (allergy|free)$", "", term)
        if term in ("", "none", "no", "nil", "na", "n/a"):
            continue
        out.update(ALIASES.get(term) or ALIASES.get(_singular(term)) or (term.replace(" ", "_"),))
    return sorted(out)


def unverifiable(allergens: Iterable[str]) -> list[str]:
    """Allergens the menu data does not track, so absence from a label proves nothing."""
    return sorted(set(allergens) - set(KNOWN))


def found_in(dish_name: str, dish_allergens: Iterable[str], avoid: Iterable[str]) -> list[str]:
    """Which of `avoid` a dish contains, by label or, where labels fall short, by name."""
    labels = set(dish_allergens)
    name = dish_name.lower()
    hits = set()
    for allergen in avoid:
        hint = NAME_HINTS.get(allergen)
        if (
            allergen in labels
            or (hint and hint.search(name))
            or (allergen not in KNOWN and allergen.replace("_", " ") in name)
        ):
            hits.add(allergen)
    return sorted(hits)
