"""Safety rules, in one place.

Search, cart, preview and checkout all call these functions, so no client (Genie, Claude Desktop,
a raw script) can reach an order by a path that skips them.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import time
from typing import Literal, Protocol

from twiggy.domain import allergens as allergy

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]

# Each diet as the set of dish kinds it permits. Tightening a diet intersects the sets.
_PERMITS: dict[str, frozenset[str]] = {
    "jain": frozenset({"jain"}),
    "veg": frozenset({"jain", "veg"}),
    "eggetarian": frozenset({"jain", "veg", "egg"}),
    "nonveg": frozenset({"jain", "veg", "egg", "nonveg"}),
}
_DIET_LABEL = {
    "jain": "Jain",
    "veg": "vegetarian",
    "eggetarian": "eggetarian",
    "nonveg": "non-vegetarian",
}


class DishLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def veg_type(self) -> str: ...
    @property
    def jain_friendly(self) -> bool: ...
    @property
    def allergens(self) -> list[str]: ...


@dataclass(frozen=True)
class Restrictions:
    """What a user may eat: profile plus anything stated for this order."""

    diet: str
    allergens: tuple[str, ...]

    def tightened(self, diet: str | None, extra_allergens: Iterable[str]) -> "Restrictions":
        """Add restrictions. This can only narrow: a laxer diet or fewer allergens is ignored."""
        merged = tuple(sorted({*self.allergens, *allergy.normalize(extra_allergens)}))
        stricter = diet if diet and _PERMITS[diet] < _PERMITS[self.diet] else self.diet
        return Restrictions(stricter, merged)


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


def check_dish(dish: DishLike, limits: Restrictions) -> list[Violation]:
    """Every reason this dish must not be sold to this user. Empty means it is safe."""
    found: list[Violation] = []
    hits = allergy.found_in(dish.name, dish.allergens, limits.allergens)
    if hits:
        names = ", ".join(h.replace("_", " ") for h in hits)
        found.append(Violation("ALLERGEN_BLOCKED", f"{dish.name} contains {names}."))
    kind = "jain" if dish.veg_type == "veg" and dish.jain_friendly else dish.veg_type
    if kind not in _PERMITS[limits.diet]:
        label = _DIET_LABEL[limits.diet]
        found.append(Violation("DIET_BLOCKED", f"{dish.name} does not fit a {label} diet."))
    return found


def needs_second_confirmation(total: int, threshold: int) -> bool:
    return total > threshold


def within_hours(open_hours: str, now: time) -> bool:
    """True if `now` falls in 'HH:MM-HH:MM', including ranges that cross midnight."""
    start, end = (time.fromisoformat(part) for part in open_hours.split("-"))
    if start <= end:
        return start <= now < end
    return now >= start or now < end
