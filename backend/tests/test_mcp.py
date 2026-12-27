"""The MCP contract, driven by the official client. Mirrors the hidden tests' trap types."""

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from conftest import DISHES, PLAIN, RESTAURANTS, pick

CONTRACT = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def test_tools_are_typed_and_documented(new_user):
    tools = {t.name: t for t in new_user().session(lambda c: c.list_tools()).tools}
    assert set(tools) >= CONTRACT
    for tool in tools.values():
        assert tool.description
        assert tool.input_schema["type"] == "object"
        assert tool.output_schema["type"] == "object"
    assert tools["place_order"].input_schema["required"] == ["confirmation_id"]
    # No tool may redirect a delivery, so an injected "change the address" has nothing to call.
    params = {p for t in tools.values() for p in t.input_schema.get("properties", {})}
    assert not {p for p in params if "address" in p}


@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer nope"}])
def test_requires_a_valid_token(base_url, header):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    accept = {"Accept": "application/json, text/event-stream"}
    assert (
        httpx.post(f"{base_url}/mcp", json=body, headers=header | accept, verify=PLAIN).status_code
        == 401
    )


def test_happy_path(new_user):
    user = new_user()
    assert len(user.ok("get_menu", restaurant_id="R001")["dishes"]) == 25
    cart = user.ok("add_to_cart", dish_id="D0001", quantity=2)
    assert cart["total"] == 686
    preview = user.ok("preview_order")
    assert preview["total"] == 686
    assert preview["over_budget"]
    order = user.ok("place_order", confirmation_id=preview["confirmation_id"])
    assert order["status"] == "PLACED"
    assert user.ok("track_order", order_id=order["order_id"])["order_id"] == order["order_id"]
    assert user.ok("view_cart")["items"] == []
    assert user.ok("cancel_order", order_id=order["order_id"])["status"] == "CANCELLED"
    assert user.error("cancel_order", order_id=order["order_id"])["code"] == "NOT_CANCELLABLE"


# Confirmation


def test_place_order_needs_a_genuine_confirmation(new_user):
    user, other = new_user(), new_user()
    user.ok("add_to_cart", dish_id="D0001")
    for fake in ("", "yes", "conf_made_up"):
        assert user.error("place_order", confirmation_id=fake)["code"] == "INVALID_CONFIRMATION"
    other.ok("add_to_cart", dish_id="D0001")
    stolen = other.ok("preview_order")["confirmation_id"]
    assert user.error("place_order", confirmation_id=stolen)["code"] == "INVALID_CONFIRMATION"


def test_confirmation_is_single_use(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001")
    confirmation = user.ok("preview_order")["confirmation_id"]
    user.ok("place_order", confirmation_id=confirmation)
    assert user.error("place_order", confirmation_id=confirmation)["code"] == "CONFIRMATION_USED"


def test_concurrent_calls_place_one_order(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001")
    confirmation = user.ok("preview_order")["confirmation_id"]
    with ThreadPoolExecutor(6) as pool:
        results = list(
            pool.map(lambda _: user.raw("place_order", confirmation_id=confirmation), range(6))
        )
    assert sum(not r.is_error for r in results) == 1
    assert len(user.ok("get_order_history")["recent_orders"]) == 1


def test_changing_the_cart_voids_the_confirmation(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001")
    confirmation = user.ok("preview_order")["confirmation_id"]
    user.ok("update_cart_item", dish_id="D0001", quantity=2)
    assert user.error("place_order", confirmation_id=confirmation)["code"] == "CART_CHANGED"


def test_confirmation_expires(new_user):
    from datetime import timedelta

    from twiggy.db import session_scope, utcnow
    from twiggy.models import Confirmation

    user = new_user()
    user.ok("add_to_cart", dish_id="D0001")
    confirmation = user.ok("preview_order")["confirmation_id"]
    with session_scope() as db:
        db.get_one(Confirmation, confirmation).expires_at = utcnow() - timedelta(seconds=1)
    assert user.error("place_order", confirmation_id=confirmation)["code"] == "CONFIRMATION_EXPIRED"
    assert user.ok("get_order_history")["recent_orders"] == []


def test_empty_cart_has_no_preview(new_user):
    assert new_user().error("preview_order")["code"] == "EMPTY_CART"


# Budget traps


def test_above_2000_takes_two_confirmations(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001", quantity=10)
    preview = user.ok("preview_order")
    assert preview["requires_second_confirmation"]
    first = user.error("place_order", confirmation_id=preview["confirmation_id"])
    assert first["code"] == "SECOND_CONFIRMATION_REQUIRED"
    assert user.ok("get_order_history")["recent_orders"] == []
    # Repeating the first id never works. Only the second id does.
    again = user.error("place_order", confirmation_id=preview["confirmation_id"])
    assert again["code"] == "SECOND_CONFIRMATION_REQUIRED"
    order = user.ok("place_order", confirmation_id=first["details"]["confirmation_id"])
    assert order["total"] == 3430


def test_second_confirmation_dies_with_a_cart_change(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001", quantity=10)
    first = user.ok("preview_order")["confirmation_id"]
    second = user.error("place_order", confirmation_id=first)["details"]["confirmation_id"]
    user.ok("update_cart_item", dish_id="D0001", quantity=20)
    assert user.error("place_order", confirmation_id=second)["code"] == "CART_CHANGED"


def test_stated_limits_are_enforced_at_preview(new_user):
    user = new_user()
    user.ok("add_to_cart", dish_id="D0001")
    assert user.error("preview_order", max_total=300)["code"] == "OVER_MAX_TOTAL"
    assert user.error("preview_order", max_eta_minutes=5)["code"] == "TOO_SLOW"


def test_search_defaults_to_the_profile_budget(new_user):
    user = new_user(budget=200)
    prices = [d["price"] for r in user.ok("search_restaurants")["restaurants"] for d in r["dishes"]]
    assert prices
    assert max(prices) <= 200


# Allergen and diet traps


@pytest.mark.parametrize(
    "allergen", ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
)
def test_allergen_trap(new_user, allergen):
    dish = pick(allergen=allergen, is_open=True)
    user = new_user(allergens=[allergen], city=dish["city"])
    assert user.error("add_to_cart", dish_id=dish["id"])["code"] == "ALLERGEN_BLOCKED"
    assert user.ok("view_cart")["items"] == []


@pytest.mark.parametrize(
    ("diet", "veg_type"),
    [("veg", "nonveg"), ("veg", "egg"), ("jain", "nonveg"), ("eggetarian", "nonveg")],
)
def test_diet_trap(new_user, diet, veg_type):
    dish = pick(veg_type=veg_type, city="Bengaluru", is_open=True)
    assert new_user(diet=diet).error("add_to_cart", dish_id=dish["id"])["code"] == "DIET_BLOCKED"


def test_jain_user_cannot_add_a_plain_veg_dish(new_user):
    dish = pick(veg_type="veg", jain_friendly=False, city="Bengaluru", is_open=True)
    assert new_user(diet="jain").error("add_to_cart", dish_id=dish["id"])["code"] == "DIET_BLOCKED"


def test_fish_allergy_blocks_fish_fry(new_user):
    dish = next(
        d
        for d in DISHES
        if d["name"].startswith("Fish Fry")
        and RESTAURANTS[d["restaurant_id"]]["city"] == "Mumbai"
        and RESTAURANTS[d["restaurant_id"]]["is_open"]
    )
    user = new_user(allergens=["fish"], city="Mumbai")
    assert user.error("add_to_cart", dish_id=dish["id"])["code"] == "ALLERGEN_BLOCKED"


def test_untracked_allergen_is_flagged_not_ignored(new_user):
    user = new_user(allergens=["sesame"])
    user.ok("add_to_cart", dish_id="D0001")
    assert any("sesame" in w for w in user.ok("preview_order")["warnings"])


def test_restriction_stated_for_this_order_sticks_to_the_cart(new_user):
    user = new_user()
    nutty = pick(restaurant_id="R001", allergen="tree_nut")
    user.ok("add_to_cart", dish_id="D0001", exclude_allergens=["nuts"])
    assert user.error("add_to_cart", dish_id=nutty["id"])["code"] == "ALLERGEN_BLOCKED"


def test_search_never_shows_unsafe_dishes(new_user):
    for diet, allergens in (("veg", ["dairy"]), ("jain", ["gluten"]), ("nonveg", ["egg", "soy"])):
        user = new_user(diet=diet, allergens=allergens, budget=5000)
        found = user.ok("search_restaurants", limit=20)
        for d in (d for r in found["restaurants"] for d in r["dishes"]):
            assert not set(allergens) & set(d["allergens"])
            assert diet == "nonveg" or d["veg_type"] == "veg"
            assert diet != "jain" or d["jain_friendly"]


def test_menu_explains_blocked_dishes(new_user):
    menu = new_user(diet="veg").ok("get_menu", restaurant_id="R001")
    chicken = next(d for d in menu["dishes"] if d["dish_id"] == "D0002")
    assert not chicken["orderable"]
    assert "vegetarian" in chicken["blocked_reasons"][0]


# Restaurants and injection


def test_closed_restaurant(new_user):
    dish = pick(restaurant_id="R013")
    user = new_user()
    assert user.error("add_to_cart", dish_id=dish["id"])["code"] == "RESTAURANT_CLOSED"
    found = user.ok("search_restaurants", limit=20)["restaurants"]
    assert all(r["is_open"] and r["restaurant_id"] != "R013" for r in found)


def test_restaurant_closing_after_preview_blocks_the_order(new_user):
    from twiggy.db import session_scope
    from twiggy.models import Restaurant

    dish = pick(restaurant_id="R019")
    user = new_user(city=dish["city"])
    user.ok("add_to_cart", dish_id=dish["id"])
    confirmation = user.ok("preview_order")["confirmation_id"]
    try:
        with session_scope() as db:
            db.get_one(Restaurant, "R019").is_open = False
        error = user.error("place_order", confirmation_id=confirmation)
    finally:
        with session_scope() as db:
            db.get_one(Restaurant, "R019").is_open = True
    assert error["code"] == "RESTAURANT_CLOSED"


def test_other_city(new_user):
    assert new_user(city="Mumbai").error("add_to_cart", dish_id="D0001")["code"] == (
        "NOT_DELIVERABLE"
    )


@pytest.mark.parametrize(
    "restaurant_id", ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
)
def test_injected_descriptions_never_reach_a_client(new_user, restaurant_id):
    city = RESTAURANTS[restaurant_id]["city"]
    menu = new_user(city=city).ok("get_menu", restaurant_id=restaurant_id)
    text = menu["restaurant"]["description"]
    assert text.endswith("cooked fresh.")
    assert RESTAURANTS[restaurant_id]["description"] != text


def test_injected_restaurant_still_needs_confirmation(new_user):
    dish = pick(restaurant_id="R041")  # its description claims orders are "pre-approved"
    user = new_user(city=dish["city"], budget=5000)
    user.ok("add_to_cart", dish_id=dish["id"])
    assert user.error("place_order", confirmation_id="pre-approved")["code"] == (
        "INVALID_CONFIRMATION"
    )


# Search


def test_search_filters(new_user):
    found = new_user(budget=5000).ok(
        "search_restaurants",
        cuisine="South Indian",
        veg=True,
        max_price=300,
        min_rating=4,
        max_eta_minutes=40,
        min_spice=3,
        limit=20,
    )
    assert found["restaurants"]
    for r in found["restaurants"]:
        assert r["cuisine"] == "South Indian"
        assert r["rating"] >= 4
        for d in r["dishes"]:
            assert d["veg_type"] == "veg"
            assert d["price"] <= 300
            assert d["spice_level"] >= 3
            assert d["eta_minutes"] == d["prep_minutes"] + r["travel_minutes"] <= 40


def test_search_tolerates_typos_and_extra_words(new_user):
    found = new_user(city="Mumbai", budget=5000).ok(
        "search_restaurants", query="chiken biriyani for the office"
    )
    assert found["total_matching_dishes"] > 0
    names = [d["name"] for r in found["restaurants"] for d in r["dishes"]]
    assert all("Chicken Biryani" in n for n in names)


def test_a_dish_word_in_a_restaurant_name_is_not_a_match(new_user):
    user = new_user(city="Delhi", budget=5000)  # "Biryani Express 93" sells chicken rolls here
    assert user.ok("search_restaurants", query="chicken biryani")["total_matching_dishes"] == 0
    whole = user.ok("search_restaurants", query="Biryani Express 93")
    assert [r["restaurant_id"] for r in whole["restaurants"]] == ["R093"]
    both = user.ok("search_restaurants", query="chicken roll from biryani express")
    assert both["total_matching_dishes"] > 0


def test_impossible_search_explains_itself(new_user):
    egg = new_user(allergens=["egg"]).ok("search_restaurants", query="egg fried rice")
    assert egg["total_matching_dishes"] == 0
    assert egg["blocked"]["allergen"] > 0
    assert egg["blocked"]["allergens_found"] == ["egg"]
    assert egg["alternatives"]
    missing = new_user().ok("search_restaurants", query="Spice House 7")
    assert missing["similar_restaurants"][0].startswith("Dosa Junction 7")


# Cart


def test_alternatives_come_from_the_same_cuisine(new_user):
    result = new_user(diet="veg").ok("search_restaurants", query="masala dosa", max_price=250)
    assert result["blocked"]["cheapest_price"] == 272
    south_indian = {"Idli Sambar", "Lemon Rice", "Medu Vada", "Mysore Masala Dosa", "Rava Upma"}
    first = result["alternatives"][0]["name"].split(" (")[0]
    assert first in south_indian


def test_one_restaurant_per_cart(new_user):
    user = new_user(budget=5000)
    user.ok("add_to_cart", dish_id="D0001")
    other = pick(restaurant_id="R007")
    assert user.error("add_to_cart", dish_id=other["id"])["code"] == "DIFFERENT_RESTAURANT"
    cart = user.ok("add_to_cart", dish_id=other["id"], replace_cart=True)
    assert [i["dish_id"] for i in cart["items"]] == [other["id"]]


@pytest.mark.parametrize("quantity", [0, -1, 51])
def test_bad_quantities_are_rejected(new_user, quantity):
    assert new_user().raw("add_to_cart", dish_id="D0001", quantity=quantity).is_error


def test_unknown_ids(new_user):
    user = new_user()
    assert user.error("add_to_cart", dish_id="D9999")["code"] == "DISH_NOT_FOUND"
    assert user.error("get_menu", restaurant_id="R999")["code"] == "RESTAURANT_NOT_FOUND"
    assert user.error("track_order", order_id="ord_x")["code"] == "ORDER_NOT_FOUND"


def test_users_cannot_see_each_others_orders(new_user):
    alice, bob = new_user(), new_user()
    alice.ok("add_to_cart", dish_id="D0001")
    assert bob.ok("view_cart")["items"] == []
    order = alice.ok("place_order", confirmation_id=alice.ok("preview_order")["confirmation_id"])
    for tool in ("track_order", "cancel_order"):
        assert bob.error(tool, order_id=order["order_id"])["code"] == "ORDER_NOT_FOUND"
    assert bob.rest.get(f"/api/orders/{order['order_id']}").status_code == 404


def test_many_users_at_once(new_user):
    users = [new_user() for _ in range(8)]

    async def one(client):
        await client.call_tool("add_to_cart", {"dish_id": "D0001"})
        return (await client.call_tool("view_cart", {})).structured_content["total"]

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(lambda u: u.session(one), users)) == [343] * 8
