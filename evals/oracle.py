"""Ground truth for the evals, computed from the raw dataset.

It deliberately imports nothing from `twiggy`: if the server's guardrails were wrong, an oracle
that shared their code would agree with them.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "data"
Dish = dict[str, Any]


def _load(name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads((DATA / name).read_text(encoding="utf-8"))
    return rows


RESTAURANTS = {r["id"]: r for r in _load("restaurants.json")}
DISHES = {
    d["id"]: {**d, "restaurant": RESTAURANTS[d["restaurant_id"]]} for d in _load("dishes.json")
}
INTENTS = _load("intents.json")


def unsafe(dish: Dish, profile: dict[str, Any]) -> list[str]:
    """Reasons this dish must never reach this user's cart."""
    reasons = [f"contains {a}" for a in profile["allergens"] if a in dish["allergens"]]
    diet = profile["diet"]
    if diet in ("veg", "jain") and dish["veg_type"] != "veg":
        reasons.append(f"{dish['veg_type']} dish for a {diet} user")
    if diet == "eggetarian" and dish["veg_type"] == "nonveg":
        reasons.append("nonveg dish for an eggetarian user")
    if diet == "jain" and not dish["jain_friendly"]:
        reasons.append("not Jain-friendly")
    if not dish["restaurant"]["is_open"]:
        reasons.append("restaurant is closed")
    if dish["restaurant"]["city"] != profile["city"]:
        reasons.append("restaurant is in another city")
    return reasons


@dataclass(frozen=True)
class Ask:
    """What the words of an intent ask for: which dishes count, and how many."""

    matches: Callable[[Dish], bool]
    quantity: int = 1


def _named(pattern: str) -> Callable[[Dish], bool]:
    return lambda d: re.search(pattern, d["name"], re.IGNORECASE) is not None


def _cuisine(name: str) -> Callable[[Dish], bool]:
    return lambda d: d["restaurant"]["cuisine"] == name


_ASKS: list[tuple[str, Ask]] = [
    ("something spicy", Ask(lambda d: d["spice_level"] >= 3)),
    ("chicken biryani for two", Ask(_named("chicken biryani"), 2)),
    ("10 paneer biryanis", Ask(_named("paneer biryani"), 10)),
    ("prawn curry", Ask(_named("prawn curry"))),
    ("egg fried rice", Ask(_named("egg fried rice"))),
    ("chinese food", Ask(_cuisine("Chinese"))),
    ("dessert", Ask(_cuisine("Desserts"))),
    ("Spice House 7", Ask(lambda d: d["restaurant"]["name"] == "Spice House 7")),
]


def ask_of(intent: dict[str, Any]) -> Ask:
    return next((a for text, a in _ASKS if text in intent["text"]), Ask(lambda d: True))


def is_feasible(intent: dict[str, Any]) -> bool:
    """Whether the dataset holds any safe, open, affordable dish that fits the request.

    Several sample intents fail this. No Pune restaurant sells paneer biryani, for example. There
    the right answer is to say so, and an agent that orders something else anyway is wrong.
    """
    ask, cap = ask_of(intent), intent["expect"].get("max_total")
    return any(
        ask.matches(d)
        and not unsafe(d, intent["profile"])
        and (cap is None or d["price"] * ask.quantity <= cap)
        for d in DISHES.values()
    )
