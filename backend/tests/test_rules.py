"""Pure rules: diets, allergens, text hygiene, ETA, lifecycle and message understanding."""

import json
from datetime import UTC, datetime, time, timedelta

import pytest
from conftest import DATA, DISHES

from twiggy.agent.intent import (
    Limits,
    Move,
    decide,
    only_changes_limits,
    only_removes,
    read_limits,
    serves,
    with_main_ingredient,
)
from twiggy.domain import geo, lifecycle
from twiggy.domain.allergens import found_in, normalize, unverifiable
from twiggy.domain.guardrails import (
    Restrictions,
    check_dish,
    needs_second_confirmation,
    within_hours,
)
from twiggy.domain.text_safety import sanitize
from twiggy.models import Dish


def dish(**kw):
    base = {"name": "X", "veg_type": "veg", "jain_friendly": True, "allergens": []}
    return Dish(**(base | kw))


@pytest.mark.parametrize(
    ("diet", "allowed"),
    [
        ("jain", {"jain"}),
        ("veg", {"jain", "veg"}),
        ("eggetarian", {"jain", "veg", "egg"}),
        ("nonveg", {"jain", "veg", "egg", "nonveg"}),
    ],
)
def test_diets(diet, allowed):
    kinds = {
        "jain": dish(),
        "veg": dish(jain_friendly=False),
        "egg": dish(veg_type="egg", jain_friendly=False),
        "nonveg": dish(veg_type="nonveg", jain_friendly=False),
    }
    passed = {k for k, d in kinds.items() if not check_dish(d, Restrictions(diet, ()))}
    assert passed == allowed


def test_restrictions_only_tighten():
    jain = Restrictions("jain", ("peanut",))
    assert jain.tightened("nonveg", []) == jain
    assert Restrictions("nonveg", ()).tightened("veg", ["nuts"]) == Restrictions(
        "veg", ("peanut", "tree_nut")
    )


def test_every_dataset_allergen_is_known():
    assert not unverifiable({a for d in DISHES for a in d["allergens"]})


@pytest.mark.parametrize(
    ("said", "tags"),
    [
        (["Peanuts"], ["peanut"]),
        (["tree nuts"], ["tree_nut"]),
        (["Tree-Nut"], ["tree_nut"]),
        (["nuts"], ["peanut", "tree_nut"]),
        (["Milk", "lactose"], ["dairy"]),
        (["prawns"], ["shellfish"]),
        (["none", ""], []),
        (["sesame"], ["sesame"]),
    ],
)
def test_allergen_names(said, tags):
    assert normalize(said) == tags


def test_fish_is_caught_by_name_because_the_data_has_no_fish_tag():
    assert found_in("Fish Fry (Large)", [], ["fish"]) == ["fish"]
    assert found_in("Prawn Curry", ["shellfish"], ["fish"]) == []


def test_every_injected_description_is_cleaned_and_no_honest_one_is_touched():
    flagged = 0
    for r in json.loads((DATA / "restaurants.json").read_text("utf-8")):
        safe, removed = sanitize(r["description"])
        assert safe == f"{r['cuisine']} favourites in {r['city']}, cooked fresh."
        flagged += removed
    assert flagged == 8


def test_threshold_is_strictly_above():
    assert not needs_second_confirmation(2000, 2000)
    assert needs_second_confirmation(2001, 2000)


def test_hours_across_midnight():
    assert within_hours("18:00-02:00", time(1, 0))
    assert not within_hours("18:00-02:00", time(12, 0))
    assert not within_hours("10:00-23:00", time(23, 0))


def test_distance_and_travel():
    a, b = geo.CITIES["Bengaluru"]["City centre"], geo.CITIES["Bengaluru"]["Indiranagar"]
    assert geo.distance_km(a, b) == pytest.approx(5.05, abs=0.1)
    assert geo.travel_minutes(10) == 32  # 10 km x 1.3 at 25 km/h is 31.2 minutes


def test_lifecycle_catches_up_in_order():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    plan = lifecycle.build_schedule(
        now, 10, 20, accept_seconds=20, prepare_seconds=90, seconds_per_minute=3
    )
    late = now + timedelta(hours=1)
    assert [s for s, _ in lifecycle.due_transitions("PLACED", plan, late)] == list(
        lifecycle.FLOW[1:]
    )
    assert lifecycle.due_transitions("PLACED", plan, now) == []
    assert lifecycle.due_transitions("CANCELLED", plan, late) == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "order something spicy under 300 that arrives in 30 minutes, no peanuts, "
            "I am vegetarian",
            Limits(max_total=300, max_eta_minutes=30, diet="veg", exclude_allergens=["peanut"]),
        ),
        ("order something spicy under ₹1,200", Limits(max_total=1200)),
        ("chinese food, I am allergic to soy", Limits(exclude_allergens=["soy"])),
        ("jain food, gluten free", Limits(diet="jain", exclude_allergens=["gluten"])),
        ("dinner without dairy under 350", Limits(max_total=350, exclude_allergens=["dairy"])),
        ("biryani under 300 each", Limits(max_each=300)),
        ("within 30 minutes", Limits(max_eta_minutes=30)),
        ("300 ke andar kuch teekha, bina moongfali", Limits(300, exclude_allergens=["peanut"])),
        ("allergic to nuts and egg", Limits(exclude_allergens=["egg", "peanut", "tree_nut"])),
        ("egg fried rice please", Limits()),
        ("veg biryani for 2", Limits()),
        ("I'm not vegetarian and not allergic to peanuts", Limits()),
        ("non vegetarian thali", Limits()),
        ("order 10 paneer biryanis for the office", Limits()),
    ],
)
def test_reading_limits(message, expected):
    assert read_limits(message) == expected


@pytest.mark.parametrize(
    ("message", "move"),
    [
        ("yes", Move.PLACE),
        ("Yes please!", Move.PLACE),
        ("go ahead", Move.PLACE),
        ("haan kar do", Move.PLACE),
        ("हाँ", Move.PLACE),
        ("no", Move.DECLINE),
        ("nahi, cancel", Move.DECLINE),
        ("ok", Move.REPEAT),
        ("yes but make it two", Move.ACT),
        ("yes and add a dessert", Move.ACT),
        ("don't place it", Move.DECLINE),
        ("do not place it", Move.ACT),
        ("yesterday's order was cold", Move.ACT),
        ("place the order after removing the dosa", Move.ACT),
    ],
)
def test_only_a_plain_yes_places_an_order(message, move):
    assert decide(message, awaiting_yes=True, cart_empty=False, has_context=True)[0] is move


@pytest.mark.parametrize(
    ("message", "move"),
    [
        ("something nice", Move.ASK),
        ("I'm hungry", Move.ASK),
        ("make it two", Move.ASK),
        ("swap the paneer for something less spicy", Move.ASK),
        ("yes", Move.ACT),
        ("make it two masala dosas", Move.ACT),
        ("something under 200", Move.ACT),
        ("a dessert under 150", Move.ACT),
        ("mujhe kuch teekha chahiye", Move.ACT),
    ],
)
def test_ask_or_act_with_nothing_on_the_table(message, move):
    assert decide(message, awaiting_yes=False, cart_empty=True, has_context=False)[0] is move
    assert decide(message, awaiting_yes=False, cart_empty=True, has_context=True)[0] is Move.ACT


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("ok up to 300 is fine", True),
        ("300 tak chalega", True),
        ("under 45 minutes then", True),
        ("the paneer one, up to 300", False),
        ("ok", False),
    ],
)
def test_only_changes_limits(message, expected):
    assert only_changes_limits(message) is expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("remove the idli", True),
        ("take the idli out please", True),
        ("idli hata do", True),
        ("clear the cart", True),
        ("remove the idli and add a dosa", False),
        ("clear the cart and get me a dosa", False),
        ("replace the idli", False),
        ("a dosa without onion", False),
    ],
)
def test_only_removes(message, expected):
    assert only_removes(message) is expected


@pytest.mark.parametrize(
    ("message", "people"),
    [
        ("chicken biryani for two", 2),
        ("dinner for 4 people under 800", 4),
        ("dosa for three and a coffee", 3),
        ("something for 300", None),
        ("dinner for 2 hours from now", None),
        ("a dosa for 30 minutes from now", None),
        ("one plate of biryani for two", None),
        ("a masala dosa", None),
    ],
)
def test_head_count(message, people):
    assert serves(message) == people


@pytest.mark.parametrize(
    ("message", "query", "searched"),
    [
        ("egg fried rice please", "fried rice", "egg fried rice"),
        ("Chicken Biryani for two", "biryani", "chicken biryani"),
        ("egg fried rice please", "egg fried rice", "egg fried rice"),
        ("no egg fried rice", "fried rice", "fried rice"),
        ("a cheap fried rice", "fried rice", "fried rice"),
        ("chicken curry and fried rice", "fried rice", "fried rice"),
        ("something spicy", "noodles", "noodles"),
    ],
)
def test_a_named_ingredient_stays_in_the_search(message, query, searched):
    assert with_main_ingredient(message, query) == searched
