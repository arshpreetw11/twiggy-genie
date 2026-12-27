"""Restaurant search and menus, always filtered through the user's restrictions."""

import difflib
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from twiggy.config import get_settings
from twiggy.domain import geo
from twiggy.domain.allergens import found_in, unverifiable
from twiggy.domain.errors import DomainError
from twiggy.domain.guardrails import Restrictions, check_dish, within_hours
from twiggy.domain.text_safety import sanitize
from twiggy.models import Cart, Dish, Restaurant, User
from twiggy.schemas import (
    BlockedMatches,
    DishOut,
    MenuDishOut,
    MenuResult,
    RestaurantOut,
    SearchHit,
    SearchResult,
)

IST = ZoneInfo("Asia/Kolkata")
CUISINES = (
    "South Indian",
    "North Indian",
    "Chinese",
    "Street Food",
    "Healthy",
    "Seafood",
    "Biryani",
    "Desserts",
)

# Words that describe a dish rather than name it, turned into filters.
_CUISINE_WORDS = {
    "dessert": "Desserts",
    "sweet": "Desserts",
    "meetha": "Desserts",
    "mithai": "Desserts",
    "light": "Healthy",
    "healthy": "Healthy",
    "snack": "Street Food",
    "chinese": "Chinese",
    "seafood": "Seafood",
}
_SPICY = {"spicy", "teekha", "tikha", "hot"}
_MILD = {"mild", "bland"}
_DIET_WORDS = {"jain": "jain", "veg": "veg", "vegetarian": "veg", "shakahari": "veg"}
_NOISE = set(
    (
        "a an and any best dinner dish eat food for from get give good i in indian item khana "
        "lunch me meal my nice nonveg of on or order please restaurant some something the to "
        "want with breakfast option options"
    ).split()
)
_SPELLING = {"biriyani": "biryani", "briyani": "biryani", "biriani": "biryani", "panir": "paneer"}


@dataclass
class SearchQuery:
    query: str | None = None
    cuisine: str | None = None
    diet: str | None = None
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    exclude_allergens: list[str] = field(default_factory=list)
    limit: int = 5


def restrictions_for(user: User, cart: Cart | None = None) -> Restrictions:
    base = Restrictions(user.diet, tuple(user.allergens))
    return base.tightened(cart.extra_diet, cart.extra_allergens) if cart else base


def is_accepting_orders(restaurant: Restaurant) -> bool:
    if not restaurant.is_open:
        return False
    if get_settings().enforce_open_hours:
        return within_hours(restaurant.open_hours, datetime.now(IST).time())
    return True


def travel_minutes_to(user: User, restaurant: Restaurant) -> int:
    return geo.travel_minutes(_km(user, restaurant))


def _km(user: User, restaurant: Restaurant) -> float:
    return geo.distance_km((user.lat, user.lng), (restaurant.lat, restaurant.lng))


def tokens(text: str) -> list[str]:
    """Lower-case words, singular, with common misspellings fixed."""
    out = []
    for word in re.findall(r"[a-z0-9]+", text.lower().replace("non-veg", "nonveg")):
        if len(word) > 3 and word.endswith("s") and word[-2] not in "si":
            word = word[:-1]
        out.append(_SPELLING.get(word, word))
    return out


def _parse(q: SearchQuery) -> tuple[SearchQuery, list[str]]:
    """Split free text into filters (cuisine, spice, diet) and the words that name something."""
    if not q.query:
        return q, []
    text = q.query
    cuisine, diet = q.cuisine, q.diet
    min_spice, max_spice = q.min_spice, q.max_spice
    for name in ("South Indian", "North Indian", "Street Food"):
        if re.search(name, text, re.IGNORECASE):
            cuisine = cuisine or name
            text = re.sub(name, " ", text, flags=re.IGNORECASE)
    words = []
    for word in tokens(text):
        if word in _CUISINE_WORDS:
            cuisine = cuisine or _CUISINE_WORDS[word]
        elif word in _SPICY:
            min_spice = min_spice if min_spice is not None else 3
        elif word in _MILD:
            max_spice = max_spice if max_spice is not None else 1
        elif word in _DIET_WORDS:
            diet = "jain" if "jain" in (diet, _DIET_WORDS[word]) else "veg"
        elif word not in _NOISE:
            words.append(word)
    parsed = replace(q, cuisine=cuisine, diet=diet, min_spice=min_spice, max_spice=max_spice)
    return parsed, words


def _correct_typos(words: list[str], vocabulary: set[str]) -> list[str]:
    out = []
    for word in words:
        close = (
            []
            if word in vocabulary or word.isdigit() or len(word) < 4
            else (difflib.get_close_matches(word, vocabulary, n=1, cutoff=0.8))
        )
        out.append(close[0] if close else word)
    return out


def _vocabulary(db: Session) -> tuple[set[str], set[str]]:
    """Every word used in dish names, and in restaurant names, in any city."""
    dishes = db.scalars(select(Dish.name).distinct())
    places = db.scalars(select(Restaurant.name))
    return {w for n in dishes for w in tokens(n)}, {w for n in places for w in tokens(n)}


def _names_match(words: list[str], dish: set[str], place: set[str], dish_words: set[str]) -> bool:
    """Whether the words name this dish, this restaurant, or this dish at this restaurant.

    Restaurant names contain dish words, so they count only if the query also has a word that can
    only be a restaurant's: "roll from Biryani Express" does, but "chicken biryani" does not and
    must not match a chicken roll sold there.
    """
    names_place = any(w in place and w not in dish_words for w in words)
    return set(words) <= (dish | place if names_place else dish)


def restaurant_out(user: User, r: Restaurant) -> RestaurantOut:
    km = _km(user, r)
    return RestaurantOut(
        restaurant_id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        rating=r.rating,
        price_band=r.price_band,
        is_open=is_accepting_orders(r),
        open_hours=r.open_hours,
        distance_km=round(km, 1),
        travel_minutes=geo.travel_minutes(km),
        description=sanitize(r.description)[0],
    )


def _dish_out(d: Dish, travel: int) -> DishOut:
    return DishOut(
        dish_id=d.id,
        name=d.name,
        price=d.price,
        veg_type=d.veg_type,  # type: ignore[arg-type]
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=d.allergens,
        rating=d.rating,
        prep_minutes=d.prep_minutes,
        eta_minutes=d.prep_minutes + travel,
    )


def _similar_restaurants(words: list[str], restaurants: list[Restaurant]) -> list[str]:
    """Near misses on a restaurant name. A shared number ("... 7") is the strongest signal."""
    scored = []
    for r in restaurants:
        shared = set(words) & set(tokens(r.name))
        if shared:
            scored.append((sum(2 if w.isdigit() else 1 for w in shared), r))
    scored.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [f"{r.name} ({r.id}, {r.cuisine})" for _, r in scored[:3]]


def search(db: Session, user: User, raw: SearchQuery, cart: Cart | None = None) -> SearchResult:
    q, words = _parse(raw)
    limits = restrictions_for(user, cart).tightened(q.diet, q.exclude_allergens)
    price_cap = q.max_price if q.max_price is not None else user.budget

    rows = db.scalars(
        select(Dish)
        .join(Dish.restaurant)
        .options(joinedload(Dish.restaurant))
        .where(Restaurant.city == user.city)
    ).all()
    restaurants = list({d.restaurant_id: d.restaurant for d in rows}.values())
    travel = {r.id: travel_minutes_to(user, r) for r in restaurants}
    name_tokens = {d.id: set(tokens(d.name)) for d in rows}
    place_tokens = {r.id: set(tokens(r.name)) for r in restaurants}
    # "biryani for the office": drop words no menu uses, if some other word carries the request.
    dish_words, place_words = _vocabulary(db)
    vocabulary = dish_words | place_words
    words = _correct_typos(words, vocabulary)
    ignored = [w for w in words if w not in vocabulary]
    if len(ignored) < len(words):
        words = [w for w in words if w in vocabulary]
    else:
        ignored = []

    blocked = BlockedMatches()
    examples: dict[str, None] = {}
    hits: list[Dish] = []
    wanted_cuisines: set[str] = set()  # of matches that had to be left out
    found_allergens: set[str] = set()
    partial: list[tuple[float, Dish]] = []

    for d in rows:
        r = d.restaurant
        if q.min_rating is not None and r.rating < q.min_rating:
            continue
        if q.min_spice is not None and d.spice_level < q.min_spice:
            continue
        if q.max_spice is not None and d.spice_level > q.max_spice:
            continue
        in_cuisine = not q.cuisine or r.cuisine.lower() == q.cuisine.lower()
        is_match = in_cuisine and _names_match(
            words, name_tokens[d.id], place_tokens[r.id], dish_words
        )
        if is_match:
            wanted_cuisines.add(r.cuisine)
        eta = d.prep_minutes + travel[r.id]

        problems = check_dish(d, limits)
        if problems:
            if is_match:
                examples.setdefault(problems[0].message)
                if any(p.code == "ALLERGEN_BLOCKED" for p in problems):
                    blocked.allergen += 1
                    found_allergens.update(found_in(d.name, d.allergens, limits.allergens))
                else:
                    blocked.diet += 1
            continue
        if not is_accepting_orders(r):
            blocked.restaurant_closed += is_match
            continue
        if price_cap is not None and d.price > price_cap:
            if is_match:
                blocked.over_max_price += 1
                blocked.cheapest_price = min(blocked.cheapest_price or d.price, d.price)
            continue
        if q.max_eta_minutes is not None and eta > q.max_eta_minutes:
            if is_match:
                blocked.too_slow += 1
                blocked.fastest_eta_minutes = min(blocked.fastest_eta_minutes or eta, eta)
            continue
        if is_match:
            hits.append(d)
        else:
            overlap = len(set(words) & name_tokens[d.id]) / len(words) if words else 0
            partial.append((overlap, d))

    def quality(d: Dish) -> float:
        return d.rating + d.restaurant.rating - (d.prep_minutes + travel[d.restaurant_id]) / 60

    hits.sort(key=quality, reverse=True)
    grouped: dict[str, list[Dish]] = defaultdict(list)
    for d in hits:  # one entry per dish name: menus repeat names at different prices
        if len(grouped[d.restaurant_id]) < 3 and all(
            d.name != other.name for other in grouped[d.restaurant_id]
        ):
            grouped[d.restaurant_id].append(d)

    alternatives: list[DishOut] = []
    if not hits:
        ranked = sorted(
            (
                (overlap + 0.6 * (d.restaurant.cuisine in wanted_cuisines), quality(d), d)
                for overlap, d in partial
            ),
            key=lambda t: t[:2],
            reverse=True,
        )
        seen: set[str] = set()
        for relevance, _, d in ranked:
            base = d.name.split(" (")[0]
            if relevance >= 0.5 and base not in seen and len(alternatives) < 3:
                seen.add(base)
                alternatives.append(_dish_out(d, travel[d.restaurant_id]))

    blocked.examples = list(examples)[:3]
    blocked.allergens_found = sorted(found_allergens)
    applied: dict[str, str | int | float | bool | list[str]] = {
        "city": user.city,
        "diet": limits.diet,
        "exclude_allergens": list(limits.allergens),
    }
    optional = {
        "query": q.query,
        "cuisine": q.cuisine,
        "words": words or None,
        "max_price": price_cap,
        "min_rating": q.min_rating,
        "max_eta_minutes": q.max_eta_minutes,
        "min_spice": q.min_spice,
        "max_spice": q.max_spice,
    }
    applied |= {k: v for k, v in optional.items() if v is not None}

    return SearchResult(
        restaurants=[
            SearchHit(
                **restaurant_out(user, ds[0].restaurant).model_dump(),
                dishes=[_dish_out(d, travel[rid]) for d in ds],
            )
            for rid, ds in list(grouped.items())[: q.limit]
        ],
        total_matching_dishes=len(hits),
        applied_filters=applied,
        blocked=blocked,
        alternatives=alternatives,
        similar_restaurants=[] if hits or not words else _similar_restaurants(words, restaurants),
        cuisines_available=sorted({r.cuisine for r in restaurants if is_accepting_orders(r)}),
        note=_search_note(
            bool(hits), limits, raw.max_price is None and price_cap is not None, ignored
        ),
    )


def _search_note(
    found: bool, limits: Restrictions, budget_is_default: bool, ignored: list[str]
) -> str:
    parts = []
    if ignored:
        parts.append(f"No menu mentions {', '.join(ignored)}, so that was ignored.")
    if not found:
        parts.append(
            "Nothing matched exactly. Tell the user why (see blocked) and offer an alternative; "
            "do not add a substitute they did not agree to."
        )
    if budget_is_default:
        parts.append("max_price came from the user's default budget; pass max_price to change it.")
    if unknown := unverifiable(limits.allergens):
        parts.append(unverifiable_warning(unknown))
    return " ".join(parts)


def unverifiable_warning(unknown: list[str]) -> str:
    names = ", ".join(u.replace("_", " ") for u in unknown)
    return f"Menus do not label {names}, so its absence cannot be guaranteed. Warn the user."


def get_restaurant(db: Session, restaurant_id: str) -> Restaurant:
    restaurant = db.get(Restaurant, restaurant_id.strip().upper())
    if restaurant is None:
        raise DomainError(
            "RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id}.", status=404
        )
    return restaurant


def get_dish(db: Session, dish_id: str) -> Dish:
    dish = db.get(Dish, dish_id.strip().upper(), options=[joinedload(Dish.restaurant)])
    if dish is None:
        raise DomainError("DISH_NOT_FOUND", f"No dish with id {dish_id}.", status=404)
    return dish


def sale_problems(user: User, dish: Dish, limits: Restrictions) -> list[tuple[str, str]]:
    """Every (code, message) that stops this user ordering this dish now, safety reasons first."""
    r = dish.restaurant
    found = [(v.code, v.message) for v in check_dish(dish, limits)]
    if not is_accepting_orders(r):
        found.append(("RESTAURANT_CLOSED", f"{r.name} is closed and not taking orders."))
    if r.city != user.city:
        found.append(("NOT_DELIVERABLE", f"{r.name} is in {r.city}, not {user.city}."))
    return found


def menu(
    db: Session,
    user: User,
    restaurant_id: str,
    *,
    query: str | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    exclude_allergens: list[str] | None = None,
    only_orderable: bool = False,
    cart: Cart | None = None,
) -> MenuResult:
    restaurant = get_restaurant(db, restaurant_id)
    q, words = _parse(SearchQuery(query=query, min_spice=min_spice, max_spice=max_spice))
    limits = restrictions_for(user, cart).tightened(q.diet, exclude_allergens or [])
    travel = travel_minutes_to(user, restaurant)
    out = []
    for d in db.scalars(select(Dish).where(Dish.restaurant_id == restaurant.id).order_by(Dish.id)):
        if (
            not set(words) <= set(tokens(d.name))
            or (max_price is not None and d.price > max_price)
            or (q.min_spice is not None and d.spice_level < q.min_spice)
            or (q.max_spice is not None and d.spice_level > q.max_spice)
        ):
            continue
        problems = [message for _, message in sale_problems(user, d, limits)]
        if problems and only_orderable:
            continue
        out.append(
            MenuDishOut(
                **_dish_out(d, travel).model_dump(),
                orderable=not problems,
                blocked_reasons=problems,
            )
        )
    out.sort(key=lambda d: not d.orderable)  # stable: orderable first, then dataset order
    unknown = unverifiable(limits.allergens)
    return MenuResult(
        restaurant=restaurant_out(user, restaurant),
        dishes=out,
        note=unverifiable_warning(unknown) if unknown else "",
    )
