"""Genie's turn logic with a scripted model, against the real MCP server.

The scripts include a hostile model: whatever it asks for, the harness must hold.
"""

import asyncio
import json

import pytest
from conftest import pick

from twiggy.agent.genie import Context, State, Turn
from twiggy.agent.llm import Completion, ToolCall
from twiggy.agent.tools import connect


class ScriptedModel:
    """Plays back completions. A step is text, or a list of (tool, args)."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.offered_tools = []

    async def complete(self, messages, tools):
        self.offered_tools.append({t["function"]["name"] for t in tools})
        self.messages = messages
        step = self.steps.pop(0)
        if isinstance(step, str):
            yield step
            yield Completion(text=step)
        else:
            calls = [
                ToolCall(id=f"c{i}", name=name, arguments=json.dumps(args))
                for i, (name, args) in enumerate(step)
            ]
            yield Completion(tool_calls=calls)


class Chat:
    def __init__(self, user):
        self.user, self.state, self.history = user, State(), []

    def say(self, message, *steps):
        self.model = ScriptedModel(*steps)
        context = Context(
            {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500},
            "dinner",
            ["Chinese", "South Indian"],
            None,
        )

        async def go():
            async with connect(self.user.token) as box:
                turn = Turn(box, self.model, self.state, self.history, context, message)
                events = [e async for e in turn.run()]
                return turn, events

        turn, self.events = asyncio.run(go())
        self.state = State.load(json.loads(json.dumps(turn.state.dump())))
        self.history += [
            {"role": "user", "content": message},
            {"role": "assistant", "content": turn.reply},
        ]
        return turn

    def calls(self):
        return [(e["name"], e["args"]) for e in self.events if e["type"] == "tool_call"]


@pytest.fixture
def chat(new_user, monkeypatch, base_url):
    from twiggy.config import get_settings

    monkeypatch.setattr(get_settings(), "mcp_url", f"{base_url}/mcp")
    return lambda **profile: Chat(new_user(**profile))


SEARCH = [("search_restaurants", {"query": "mysore masala dosa"})]


def dosa(chat, message="mysore masala dosa"):
    """Search, add the first hit and preview it."""
    first = chat.user.ok("search_restaurants", query="mysore masala dosa")
    dish = first["restaurants"][0]["dishes"][0]
    turn = chat.say(message, SEARCH, [("add_to_cart", {"dish_id": dish["dish_id"]})], "Added.")
    return turn, dish


def test_preview_then_yes_places_the_order(chat):
    c = chat()
    turn, dish = dosa(c)
    assert turn.kind == "preview"  # the scripted model never called preview_order itself
    assert f"₹{dish['price']}" in turn.reply
    assert c.user.ok("get_order_history")["recent_orders"] == []
    turn = c.say("yes")  # no model steps: placing must not need one
    assert turn.kind == "order_placed"
    assert len(c.user.ok("get_order_history")["recent_orders"]) == 1
    assert c.state.pending is None


def test_model_is_never_offered_place_order(chat):
    c = chat()
    dosa(c)
    assert all("place_order" not in tools for tools in c.model.offered_tools)


def test_false_claim_of_ordering_is_replaced(chat):
    turn = chat().say("get me a dosa quickly", "Great news, your order has been placed!")
    assert "Nothing has been ordered" in turn.reply


def test_yes_with_an_edit_is_an_edit(chat):
    c = chat()
    _, dish = dosa(c)
    turn = c.say(
        "yes but make it two",
        [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 2})],
        "Done.",
    )
    assert turn.kind == "preview"
    assert c.user.ok("get_order_history")["recent_orders"] == []
    assert c.say("yes").kind == "order_placed"
    assert c.user.ok("track_order")["items"][0]["quantity"] == 2


def test_ok_is_not_a_yes_and_no_keeps_the_cart(chat):
    c = chat()
    dosa(c)
    assert c.say("ok").kind == "preview"
    c.say("no")
    assert c.state.pending is None
    assert c.user.ok("view_cart")["items"]
    assert c.user.ok("get_order_history")["recent_orders"] == []


def test_large_order_takes_two_yeses(chat):
    c = chat()
    _, dish = dosa(c)
    c.say(
        "make it 12",
        [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 12})],
        [("preview_order", {})],
    )
    assert c.say("yes").kind == "second_confirmation"
    assert c.user.ok("get_order_history")["recent_orders"] == []
    assert c.say("yes").kind == "order_placed"


def test_cart_changed_elsewhere_shows_a_new_preview(chat):
    c = chat()
    _, dish = dosa(c)
    c.user.ok("update_cart_item", dish_id=dish["dish_id"], quantity=3)  # say, from Cursor
    turn = c.say("yes")
    assert turn.kind == "preview"
    assert "3 ×" in turn.reply
    assert c.say("yes").kind == "order_placed"


def test_stated_limits_are_added_to_every_call(chat):
    c = chat()
    c.say(
        "something spicy under 300 in 45 minutes, no peanuts, I am vegetarian",
        [("search_restaurants", {"min_spice": 3, "max_price": 900, "diet": "nonveg"})],
        "Here are some options.",
        "Here they are again.",
    )
    _, args = c.calls()[0]
    assert args["max_price"] == 300
    assert args["max_eta_minutes"] == 45
    assert args["exclude_allergens"] == ["peanut"]
    assert args["diet"] == "veg"


def test_a_new_budget_replaces_the_one_the_model_remembers(chat):
    c = chat()
    search = {"query": "paneer butter masala", "max_price": 100}
    c.say("paneer butter masala under 100", [("search_restaurants", search)], "None.")
    c.say("ok, up to 450 is fine", [("search_restaurants", search)], "Found some.")
    assert c.calls()[0][1]["max_price"] == 450


def test_a_raised_budget_goes_back_to_the_dish_that_was_too_expensive(chat):
    c = chat()
    search = [("search_restaurants", {"query": "masala dosa"})]
    c.say("masala dosa under 250", search, "None.")
    substitute = c.state.offered[0]["dish_id"]
    add = [("add_to_cart", {"dish_id": substitute})]
    c.say("ok up to 300 is fine", add, search, "Found it.")
    assert any("Search for it again now" in str(m["content"]) for m in c.model.messages)
    assert any(e.get("code") == "SUBSTITUTE_NEEDS_CONSENT" for e in c.events)
    assert c.user.ok("view_cart")["items"] == []


def test_yes_to_the_cheapest_price_gets_that_dish(chat):
    c = chat()
    search = [("search_restaurants", {"query": "paneer butter masala"})]
    turn = c.say("paneer butter masala under 100", search, "None.")
    assert "Is that okay" in turn.reply
    turn = c.say("yes", search, "Found it.")
    price = c.calls()[0][1]["max_price"]
    assert f"₹{price}" in c.history[1]["content"]
    assert c.state.offered[0]["price"] == price


def test_genie_searches_before_it_asks(chat):
    c = chat()
    ask = [("ask_user", {"question": "Which restaurant?"})]
    turn = c.say("get me a mysore masala dosa", ask, SEARCH, ask)
    assert [name for name, _ in c.calls()] == ["search_restaurants"]
    assert turn.kind == "question"  # after looking, one question is allowed


def test_an_edit_that_breaks_the_stated_budget_asks_first(chat):
    c = chat()
    turn, dish = dosa(c, "mysore masala dosa under 450")
    assert turn.kind == "preview"
    double = [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 2})]
    turn = c.say("make it two", double, [("preview_order", {})])
    assert turn.kind == "question"
    assert "over the ₹450 you set" in turn.reply
    turn = c.say("yes")  # agrees to the amount. Ordering takes another yes
    assert turn.kind == "preview"
    assert c.user.ok("get_order_history")["recent_orders"] == []
    assert c.say("yes").kind == "order_placed"


def test_removing_the_last_dish_leaves_the_cart_empty(chat):
    c = chat()
    _, dish = dosa(c)
    remove = [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 0})]
    turn = c.say("remove the dosa", remove, [("preview_order", {})])
    assert turn.kind == "question"
    assert "empty" in turn.reply
    assert c.user.ok("view_cart")["items"] == []


def test_a_removed_dish_is_not_added_back(chat):
    c = chat()
    _, dish = dosa(c)
    side = c.user.ok("get_menu", restaurant_id=c.user.ok("view_cart")["restaurant_id"])["dishes"]
    other = next(d for d in side if d["name"] != dish["name"])
    c.user.ok("add_to_cart", dish_id=other["dish_id"])
    remove = [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 0})]
    turn = c.say("remove the dosa", remove, [("add_to_cart", {"dish_id": dish["dish_id"]})], "Ok.")
    assert turn.kind == "preview"
    assert [i["dish_id"] for i in c.user.ok("view_cart")["items"]] == [other["dish_id"]]


def test_guessed_restaurant_id_is_refused(chat):
    c = chat()
    c.say("the menu at Chaat Hub", [("get_menu", {"restaurant_id": "R001"})], "Sorry.")
    assert any(e.get("code") == "UNKNOWN_RESTAURANT" for e in c.events)
    c.say("Spice House 7", [("search_restaurants", {"query": "Spice House 7"})], "")
    c.say("the first one", [("get_menu", {"restaurant_id": "R007"})], "Here is the menu.")
    assert c.calls()[0][0] == "get_menu"


def test_reason_for_a_missing_restaurant_is_not_left_to_the_model(chat):
    c = chat()
    turn = c.say(
        "order from Spice House 7",
        [("search_restaurants", {"query": "Spice House 7"})],
        [("get_menu", {"restaurant_id": "R007"})],
        "Spice House 7 is closed. Would you like Dosa Junction 7?",
    )
    assert turn.kind == "question"
    assert "closed" not in turn.reply
    assert "Dosa Junction 7" in turn.reply


def test_over_budget_cart_goes_back_to_the_model(chat):
    c = chat()
    found = c.user.ok("search_restaurants", query="mysore masala dosa", max_price=300)
    dish = found["restaurants"][0]["dishes"][0]
    turn = c.say(
        "mysore masala dosa under 300",
        SEARCH,
        [("add_to_cart", {"dish_id": dish["dish_id"], "quantity": 2})],
        [("preview_order", {})],
        [("update_cart_item", {"dish_id": dish["dish_id"], "quantity": 1})],
        [("preview_order", {})],
    )
    assert turn.kind == "preview"
    assert c.user.ok("view_cart")["total"] <= 300


def test_substitute_needs_consent(chat):
    c = chat(allergens=["egg"])
    options = c.user.ok("search_restaurants", query="egg fried rice")["alternatives"]
    add = [("add_to_cart", {"dish_id": options[0]["dish_id"]})]
    turn = c.say(
        "egg fried rice please",
        [("search_restaurants", {"query": "egg fried rice"})],
        add,
        "Egg fried rice contains egg. Would you like this instead?",
    )
    assert any(e.get("code") == "SUBSTITUTE_NEEDS_CONSENT" for e in c.events)
    assert turn.kind == "question"
    assert c.user.ok("view_cart")["items"] == []
    assert c.say("yes, get that one", add, "Added.").kind == "preview"


def test_invented_dish_id_is_refused(chat):
    c = chat()
    c.say("a dosa", [("add_to_cart", {"dish_id": "D1234"})], "I couldn't find one.")
    assert any(e.get("code") == "UNKNOWN_DISH" for e in c.events)


def test_unsafe_dish_is_refused_even_if_the_model_insists(chat):
    c = chat(diet="veg")
    chicken = pick(restaurant_id="R001", veg_type="nonveg")
    c.state.offered = [
        {"dish_id": chicken["id"], "name": "x", "price": 1, "restaurant": "", "cuisine": None}
    ]
    c.say("chicken please", [("add_to_cart", {"dish_id": chicken["id"]})], "Sorry, no.")
    assert c.user.ok("view_cart")["items"] == []


def test_one_question_then_act(chat):
    c = chat()
    turn = c.say("something nice")
    assert turn.kind == "question"
    assert turn.reply.count("?") == 1
    c.say("hmm, curry then", "Sure.")
    assert "ask_user" not in c.model.offered_tools[0]
    c = chat()
    ask = [("ask_user", {"question": "Veg or not? Spicy? Budget?"})]
    turn = c.say("a good paneer dish", [("search_restaurants", {"query": "paneer"})], ask, ask)
    assert turn.reply == "Veg or not?"


@pytest.mark.parametrize(
    ("profile", "message", "query", "reason"),
    [
        ({"allergens": ["egg"]}, "egg fried rice", {"query": "egg fried rice"}, "contains egg"),
        ({"city": "Pune"}, "chicken biryani", {"query": "chicken biryani"}, "couldn't find"),
        ({"diet": "jain"}, "aloo paratha", {"query": "aloo paratha"}, "Jain diet"),
        ({}, "masala dosa under 50", {"query": "masala dosa"}, "The cheapest is ₹"),
        ({}, "spice house 7", {"query": "Spice House 7"}, "Dosa Junction 7"),
        ({}, "mujhe masala dosa chahiye 50 ke andar", {"query": "masala dosa"}, "nahi mila"),
    ],
)
def test_the_reason_for_no_comes_from_the_data(chat, profile, message, query, reason):
    turn = chat(**profile).say(message, [("search_restaurants", query)], "How about a salad?")
    assert turn.kind == "question"
    assert reason in turn.reply
    assert "salad?" not in turn.reply


def test_repeated_dead_ends_stop_early(chat):
    c = chat()
    search = [("search_restaurants", {"query": "sushi"})]
    assert "couldn't find sushi" in c.say("sushi please", search, search, search, search).reply
    assert len(c.model.steps) == 2


def test_you_choose_makes_the_agent_choose(chat):
    c = chat(allergens=["egg"])
    options = c.user.ok("search_restaurants", query="egg fried rice")["alternatives"]
    c.say(
        "egg fried rice please",
        [("search_restaurants", {"query": "egg fried rice"})],
        "That has egg. I can offer something else.",
    )
    turn = c.say(
        "you choose",
        "Which one would you like?",  # dithers, and gets one nudge
        [("add_to_cart", {"dish_id": options[0]["dish_id"]})],
        "Added.",
    )
    assert "ask_user" not in c.model.offered_tools[0]
    assert turn.kind == "preview"


def test_empty_model_reply_gets_one_retry(chat):
    assert chat().say("a masala dosa", "", "We have several.").reply == "We have several."


def test_model_outage_is_reported(base_url, new_user):
    user = new_user()
    with user.rest.stream("POST", "/api/chat", json={"message": "a masala dosa"}) as stream:
        body = "".join(stream.iter_text())
    assert "can't reach my language model" in body


def test_someone_elses_chat_is_hidden(new_user):
    alice, bob = new_user(), new_user()
    with alice.rest.stream("POST", "/api/chat", json={"message": "something nice"}) as stream:
        first = json.loads(next(stream.iter_lines()).removeprefix("data: "))
    body = {"message": "hi", "session_id": first["session_id"]}
    assert bob.rest.post("/api/chat", json=body).status_code == 404


def test_a_dish_for_two_is_two_plates_even_if_the_model_adds_one(chat):
    c = chat()
    dosa(c, "mysore masala dosa for two")
    assert [i["quantity"] for i in c.user.ok("view_cart")["items"]] == [2]


@pytest.mark.parametrize(
    "question", ["Shall I add it?", [("ask_user", {"question": "Shall I add it?"})]]
)
def test_a_clear_order_is_not_met_with_a_question(chat, question):
    """The preview is the question. Asking before it costs the user an extra turn."""
    c = chat()
    dish = c.user.ok("search_restaurants", query="mysore masala dosa")["restaurants"][0]["dishes"][
        0
    ]
    add = [("add_to_cart", {"dish_id": dish["dish_id"]})]
    assert c.say("get me a mysore masala dosa", SEARCH, question, add, "Added.").kind == "preview"


def test_a_question_about_the_menu_gets_an_answer(chat):
    c = chat()
    turn = c.say("which mysore masala dosas do you have", SEARCH, "Two places have it.")
    assert turn.reply == "Two places have it."
    assert c.user.ok("view_cart")["items"] == []


def test_dropping_the_allergen_from_the_search_does_not_hide_the_refusal(chat):
    c = chat(allergens=["egg"])
    turn = c.say(
        "egg fried rice please", [("search_restaurants", {"query": "fried rice"})], "Sorry."
    )
    assert c.calls()[0][1]["query"] == "egg fried rice"
    assert "egg" in turn.reply
    assert c.user.ok("view_cart")["items"] == []
