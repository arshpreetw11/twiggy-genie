"""One Genie turn: decide in code, act through MCP, and never order without a yes.

The model never sees place_order. When the user's message is a clear yes to the preview on
screen, `_place` sends the stored confirmation id. Anything else goes to the model, which can
search and edit the cart but cannot buy.
"""

import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any

from openai import OpenAIError

from twiggy.agent import intent, prompt, replies
from twiggy.agent.intent import Limits, Move
from twiggy.agent.llm import Completion, Model, ToolCall, cost_of
from twiggy.agent.tools import Toolbox, ToolResult
from twiggy.config import get_settings
from twiggy.services.catalog import tokens

log = logging.getLogger("uvicorn.error")

Event = dict[str, Any]

ASK_USER = {
    "type": "function",
    "function": {
        "name": "ask_user",
        "description": "Ask the user one short clarifying question and wait for the answer.",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
}
_CHANGES_CART = {"add_to_cart", "update_cart_item"}
_CLAIMS_ORDERED = re.compile(
    r"\b(order (has been|is|was) (now )?(placed|confirmed)|i('ve| have) (placed|ordered))\b", re.I
)


@dataclass
class Context:
    """Who is ordering, and what fits the time of day."""

    profile: dict[str, Any]
    meal: str
    cuisines: list[str]
    usual: str | None


@dataclass
class State:
    """What a conversation remembers between turns (stored as JSON)."""

    limits: Limits = field(default_factory=Limits)
    pending: dict[str, Any] | None = None  # the preview awaiting a yes
    offered: list[dict[str, Any]] = field(default_factory=list)  # dishes already mentioned
    places: dict[str, str] = field(default_factory=dict)  # restaurant ids seen, with names
    unmet: dict[str, Any] | None = None  # the request the last reply had to turn down
    raise_to: dict[str, Any] | None = None  # the higher limit the last reply asked about
    just_asked: bool = False

    @classmethod
    def load(cls, raw: dict[str, Any]) -> "State":
        return cls(**{**raw, "limits": Limits(**raw.get("limits", {}))})

    def dump(self) -> dict[str, Any]:
        return {
            "limits": self.limits.as_dict(),
            "pending": self.pending,
            "offered": self.offered[:30],
            "places": dict(list(self.places.items())[-20:]),
            "unmet": self.unmet,
            "raise_to": self.raise_to,
            "just_asked": self.just_asked,
        }


@dataclass
class _Unmet:
    """A search that found nothing. Dishes that don't fit it are substitutes and need consent."""

    words: set[str]
    cuisine: str | None

    def satisfied_by(self, dish: dict[str, Any]) -> bool:
        return self.words <= set(tokens(dish["name"])) and self.cuisine in (None, dish["cuisine"])


class Turn:
    def __init__(
        self,
        box: Toolbox,
        model: Model,
        state: State,
        history: list[dict[str, Any]],
        context: Context,
        message: str,
    ) -> None:
        self.box, self.model, self.state = box, model, state
        self.history, self.context, self.message = history, context, message
        self.hinglish = intent.is_hinglish(message)
        self.reply = ""
        self.kind = "message"
        self.cart: dict[str, Any] = {}
        self._unmet: list[_Unmet] = []
        self._dead_end: dict[str, Any] | None = None  # the last search, if it found nothing
        self._found = False  # a search this turn returned dishes
        self._removing = False  # the user only wants something taken out
        self._delegated = False  # the user said "you choose" about dishes already on the table
        self._shown: list[dict[str, Any]] = []
        self._tool_calls = self._model_calls = self._tokens_in = self._tokens_out = 0

    async def run(self) -> AsyncIterator[Event]:
        started = time.perf_counter()
        self.cart = (await self.box.call("view_cart", {})).data
        if self.cart["items"]:
            self.state.places[self.cart["restaurant_id"]] = self.cart["restaurant_name"]
        self._stated_now = intent.read_limits(self.message)
        self.state.limits = self.state.limits.merge(self._stated_now)
        raise_to, self.state.raise_to = self.state.raise_to, None
        move, why = intent.decide(
            self.message,
            awaiting_yes=self.state.pending is not None,
            awaiting_limit=raise_to is not None,
            cart_empty=not self.cart["items"],
            has_context=bool(self.state.offered) or self.state.just_asked,
        )
        yield {"type": "decision", "move": move.value, "why": why}

        if move is Move.PLACE:
            async for event in self._place():
                yield event
        elif move is Move.RAISE and raise_to:
            self.state.limits = replace(self.state.limits, **raise_to)
            if self.state.unmet:  # the limit had ruled out a search, not a cart
                self._stated_now = self.state.limits
                async for event in self._act(limit_raised=True):
                    yield event
            else:
                async for event in self._preview():
                    yield event
                if self.kind != "preview" and not self._offered_to_raise():
                    self._say(replies.preview_failed(self._last.data))
        elif move is Move.DECLINE:
            self.state.pending = None
            self._say(replies.declined(self.hinglish))
        elif move is Move.REPEAT and self.state.pending:
            self._say(replies.say_yes(self.state.pending["total"], self.hinglish), "preview")
        elif move is Move.ASK:
            self._say(self._clarifying_question(), "question")
        else:
            async for event in self._act():
                yield event

        self.state.just_asked = self.kind == "question"
        yield {"type": "message", "text": self.reply, "kind": self.kind, "options": self._shown[:4]}
        yield {
            "type": "done",
            "kind": self.kind,
            "tool_calls": self._tool_calls,
            "model_calls": self._model_calls,
            "tokens_in": self._tokens_in,
            "tokens_out": self._tokens_out,
            "cost_usd": cost_of(self._tokens_in, self._tokens_out),
            "latency_ms": round((time.perf_counter() - started) * 1000),
        }

    def _say(self, text: str, kind: str = "message") -> None:
        self.reply, self.kind = text, kind

    def _clarifying_question(self) -> str:
        if intent.is_bare_reference(self.message):
            return replies.ask_nothing_to_edit(self.hinglish)
        c = self.context
        return replies.ask_what(c.meal, c.cuisines, c.usual, self.hinglish)

    # Placing an order (no model involved)

    async def _place(self) -> AsyncIterator[Event]:
        assert self.state.pending is not None  # noqa: S101  guaranteed by intent.decide
        args = {"confirmation_id": self.state.pending["confirmation_id"]}
        async for event in self._traced("place_order", args):
            yield event
        result = self._last
        if result.ok:
            # The order is done: its limits and suggestions must not leak into the next one.
            self.state = State()
            self.cart = (await self.box.call("view_cart", {})).data
            yield {"type": "cart", "cart": self.cart}
            yield {"type": "order", "order": result.data}
            self._say(replies.placed(result.data, self.hinglish), "order_placed")
        elif result.data["code"] == "SECOND_CONFIRMATION_REQUIRED":
            self.state.pending = dict(result.data["details"])
            total = result.data["details"]["total"]
            self._say(replies.second_confirmation(total, self.hinglish), "second_confirmation")
        else:  # expired, or something changed since the preview: show it again, ask again
            self.state.pending = None
            async for event in self._preview(lead=replies.look_again(result.data, self.hinglish)):
                yield event
            if self.kind != "preview":
                self._say(replies.preview_failed(self._last.data))

    # Working towards a cart (model in the loop)

    async def _act(self, limit_raised: bool = False) -> AsyncIterator[Event]:
        # Whatever happens next, the preview on screen is no longer what the user is discussing.
        self.state.pending = None
        on_the_table = bool(self.state.offered) or self.state.just_asked
        self._delegated = on_the_table and intent.delegates(self.message)
        may_ask = not (self.state.just_asked or self._delegated)
        editing = bool(self.cart["items"])
        self._removing = editing and intent.only_removes(self.message)
        unmet, self.state.unmet = self.state.unmet, None
        limit_raised = limit_raised or intent.only_changes_limits(self.message)
        if unmet and limit_raised and not self._delegated:
            # "Up to 300 is fine" is about the dish that was too expensive, not the substitutes.
            self._unmet.append(_Unmet(set(unmet["words"]), unmet["cuisine"]))
            retry = str(unmet["asked"])
        else:
            retry = ""
        specs = await self.box.specs(exclude={"place_order", "view_cart"})
        if may_ask:
            specs.append(ASK_USER)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": prompt.SYSTEM},
            *({"role": m["role"], "content": m["content"]} for m in self.history[-10:]),
            {"role": "system", "content": self._facts(may_ask, retry)},
            {"role": "user", "content": self.message},
        ]
        cart_changed = nudged = False

        for _ in range(get_settings().agent_max_steps):
            completion = Completion()
            try:
                async for part in self.model.complete(messages, specs):
                    if isinstance(part, str):
                        yield {"type": "text", "delta": part}
                    else:
                        completion = part
            except OpenAIError as exc:
                log.error("Genie got no answer from a model: %s", type(exc).__name__)
                self._say(replies.NO_MODEL, "error")
                return
            self._model_calls += 1
            self._tokens_in += completion.tokens_in
            self._tokens_out += completion.tokens_out

            if not completion.tool_calls:
                if cart_changed and not self.cart["items"]:
                    self._say(replies.cart_emptied(self.hinglish), "question")
                    return
                if not cart_changed:
                    empty = not (completion.text or self._dead_end)
                    early = completion.text.rstrip().endswith("?") and self._must_look_first()
                    if (self._delegated or empty or early or self._hesitates()) and not nudged:
                        nudged = True
                        messages.append({"role": "assistant", "content": completion.text or "..."})
                        messages.append({"role": "user", "content": self._nudge()})
                        continue
                    self._finish_with(completion.text)
                    return
                async for event in self._preview():  # the model forgot: always show a preview
                    yield event
                if self.kind == "preview" or (editing and self._offered_to_raise()):
                    return
                messages.append({"role": "assistant", "content": completion.text or "..."})
                messages.append({"role": "user", "content": self._repair_note()})
                continue

            messages.append(_assistant_message(completion))
            for call in completion.tool_calls:
                if call.name == "ask_user":
                    if (self._must_look_first() or self._hesitates()) and not nudged:
                        nudged = True
                        note = {"role": "tool", "tool_call_id": call.id, "content": self._nudge()}
                        messages.append(note)
                        continue
                    question = str((call.parsed() or {}).get("question", "")).strip()
                    self._finish_with(_one_question(question))
                    self.kind = "question"
                    return
                if call.name == "preview_order":
                    if cart_changed and not self.cart["items"]:
                        self._say(replies.cart_emptied(self.hinglish), "question")
                        return
                    async for event in self._preview():
                        yield event
                    if self.kind == "preview" or (editing and self._offered_to_raise()):
                        return
                    content = json.dumps(self._last.data, ensure_ascii=False)
                else:
                    async for event in self._use(call):
                        yield event
                    changed = self._last.ok and call.name in _CHANGES_CART
                    cart_changed = cart_changed or changed
                    if changed and self._removing and not self.cart["items"]:
                        self._say(replies.cart_emptied(self.hinglish), "question")
                        return
                    content = (
                        prompt.compact_result(call.name, self._last.data)
                        if self._last.ok
                        else json.dumps(self._last.data, ensure_ascii=False)
                    )
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
            if len(self._unmet) >= 2 and self._dead_end and not cart_changed:
                self._finish_with("")
                return

        if cart_changed:
            async for event in self._preview():
                yield event
            if self.kind != "preview" and not self._offered_to_raise():
                self._say(replies.preview_failed(self._last.data))
        else:
            self._finish_with("")

    def _offered_to_raise(self) -> bool:
        """If the cart broke a limit the user stated, ask about the limit.

        "Make it two" can cost more than "under ₹300" allowed. Which of the two gives way is the
        user's call. Left alone, the model swaps the dish for a cheaper one.
        """
        code, details = self._last.data.get("code"), self._last.data.get("details", {})
        if code == "OVER_MAX_TOTAL":
            self.state.raise_to = {"max_total": details["total"]}
        elif code == "TOO_SLOW":
            self.state.raise_to = {"max_eta_minutes": details["eta_minutes"]}
        else:
            return False
        self._shown = []
        self._say(replies.ask_to_raise(details, self.hinglish), "question")
        return True

    def _facts(self, may_ask: bool, retry: str) -> str:
        return prompt.turn_context(
            profile=self.context.profile,
            meal=self.context.meal,
            cart=self.cart,
            limits=self.state.limits.as_dict(),
            offered=self.state.offered,
            places=self.state.places,
            may_ask=may_ask,
            retry=retry,
        )

    def _finish_with(self, text: str) -> None:
        if self._dead_end:
            # Why something can't be ordered may be an allergy. That is stated from the search
            # result, not left to the model to remember.
            self._say(replies.nothing_fits(self._dead_end, self.hinglish), "question")
            self.state.raise_to = replies.limit_to_raise(self._dead_end)
            applied = self._dead_end["applied_filters"]
            self.state.unmet = {
                "asked": applied.get("query") or applied.get("cuisine") or "",
                "words": applied.get("words", []),
                "cuisine": applied.get("cuisine"),
            }
        elif not text:
            self._say(replies.OUT_OF_STEPS, "question")
        elif _CLAIMS_ORDERED.search(text) and not self.state.pending:
            self._say(replies.NOT_PLACED)
        else:
            self._say(text, "question" if text.rstrip().endswith("?") else "message")

    def _must_look_first(self) -> bool:
        """The message was specific enough to act on, so a search comes before any question.

        Edits are the exception: "remove the paneer" may need a question if the cart has two.
        """
        return self._tool_calls == 0 and not intent.is_bare_reference(self.message)

    def _hesitates(self) -> bool:
        """The user ordered something, a search found it, and the model wants to ask first.

        The preview already asks, so "shall I add it?" only costs the user a turn.
        """
        return (
            self._found
            and not self._unmet
            and not self.cart["items"]
            and not intent.is_browsing(self.message)
        )

    def _nudge(self) -> str:
        if self._delegated:
            return "[App] The user left the choice to you. Pick the best fit and call add_to_cart."
        if self._must_look_first():
            return "[App] Search before you ask: the app needs no restaurant name to find a dish."
        if self._hesitates():
            return (
                "[App] Do not ask or list options. Pick the best-rated dish you found that fits "
                "and call add_to_cart. The user then sees a preview and can still change it."
            )
        return "[App] Your reply was empty. Continue with a tool call, or answer the user."

    def _repair_note(self) -> str:
        return (
            f"[App] The preview failed: {self._last.data['message']} "
            "Fix the cart with the tools, or explain the problem to me."
        )

    async def _preview(self, lead: str = "") -> AsyncIterator[Event]:
        limits = self.state.limits
        args = {"max_total": limits.max_total, "max_eta_minutes": limits.max_eta_minutes}
        async for event in self._traced("preview_order", {k: v for k, v in args.items() if v}):
            yield event
        if self._last.ok:
            data = self._last.data
            self.state.pending = {
                "confirmation_id": data["confirmation_id"],
                "total": data["total"],
            }
            self._shown = []
            yield {"type": "preview", "preview": data}
            self._say(replies.preview(data, self.hinglish, lead), "preview")

    async def _use(self, call: ToolCall) -> AsyncIterator[Event]:
        """Run one model-chosen tool call, after tightening its arguments."""
        args = call.parsed()
        if args is None:
            self._refuse("INVALID_ARGUMENTS", "Arguments must be a JSON object.")
            return
        args = self._tighten(call.name, {k: v for k, v in args.items() if v is not None})
        refusal = None
        if call.name == "add_to_cart":
            refusal = self._needs_consent(args)
        elif call.name == "get_menu" and args.get("restaurant_id") not in self.state.places:
            refusal = "UNKNOWN_RESTAURANT", "Search for the restaurant by name first to get its id."
        if refusal:
            self._refuse(*refusal)
            yield {"type": "guard", "code": refusal[0], "message": refusal[1]}
            return
        async for event in self._traced(call.name, args):
            yield event
        if not self._last.ok:
            return
        if call.name in _CHANGES_CART:
            self.cart = self._last.data
            yield {"type": "cart", "cart": self.cart}
        elif call.name == "cancel_order":
            yield {"type": "order", "order": self._last.data}
        else:
            self._remember_dishes(call.name, self._last.data)

    def _tighten(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Apply the limits the user stated, whether or not the model passed them on."""
        limits = self.state.limits
        cap = limits.max_each or limits.max_total
        if tool in ("search_restaurants", "get_menu") and cap:
            # A tighter cap from the model is fine (two dishes under ₹300 in all), unless the user
            # has just named a new amount and the model is repeating the old one.
            restated = self._stated_now.max_each or self._stated_now.max_total
            args["max_price"] = cap if restated else min(args.get("max_price", cap), cap)
        if tool == "search_restaurants" and limits.max_eta_minutes:
            asked = args.get("max_eta_minutes", limits.max_eta_minutes)
            args["max_eta_minutes"] = min(asked, limits.max_eta_minutes)
        if tool == "get_menu":
            args["only_orderable"] = True
        if tool in ("search_restaurants", "get_menu", "add_to_cart") and limits.exclude_allergens:
            given = args.get("exclude_allergens")
            named = given if isinstance(given, list) else []
            args["exclude_allergens"] = sorted({*named, *limits.exclude_allergens})
        if tool in ("search_restaurants", "add_to_cart") and limits.diet:
            args["diet"] = limits.diet
        if tool == "search_restaurants" and args.get("query") and not self._unmet:
            args["query"] = intent.with_main_ingredient(self.message, str(args["query"]))
        # "Biryani for two" is two plates. The first dish added is the main one.
        people = intent.serves(self.message)
        first_dish = tool == "add_to_cart" and not self.cart["items"]
        if first_dish and people and args.get("quantity", 1) == 1:
            args["quantity"] = people
        return args

    def _needs_consent(self, args: dict[str, Any]) -> tuple[str, str] | None:
        if self._removing:
            return "NOTHING_TO_ADD", "The user only asked to remove something. Add nothing."
        dish = next((d for d in self.state.offered if d["dish_id"] == args.get("dish_id")), None)
        if dish is None:
            return "UNKNOWN_DISH", "Use a dish_id from a search or menu result in this chat."
        if not self._delegated and not self._meets_request(dish):
            return (
                "SUBSTITUTE_NEEDS_CONSENT",
                f"{dish['name']} is not what the user asked for. Tell them why their choice is "
                "not available, offer this instead, and wait for their answer.",
            )
        return None

    def _meets_request(self, dish: dict[str, Any]) -> bool:
        return all(unmet.satisfied_by(dish) for unmet in self._unmet)

    def _remember_dishes(self, tool: str, data: dict[str, Any]) -> None:
        found: list[dict[str, Any]] = []
        if tool == "search_restaurants":
            self._found = self._found or bool(data["restaurants"])
            for r in data["restaurants"]:
                self.state.places[r["restaurant_id"]] = r["name"]
                found += [_brief(d, r["name"], r["cuisine"]) for d in r["dishes"]]
            self._dead_end = None if data["total_matching_dishes"] else data
            if self._dead_end:
                applied = data["applied_filters"]
                self._unmet.append(_Unmet(set(applied.get("words", [])), applied.get("cuisine")))
                found += [_brief(d, "", None) for d in data["alternatives"]]
                for place in data["similar_restaurants"]:  # "Dosa Junction 7 (R007, Desserts)"
                    name, _, rest = place.partition(" (")
                    self.state.places[rest.partition(",")[0]] = name
        elif tool == "get_menu":
            r = data["restaurant"]
            found = [_brief(d, r["name"], r["cuisine"]) for d in data["dishes"]]
            # A look at another restaurant's menu doesn't change why the first choice failed.
            if any(self._meets_request(d) for d in found):
                self._dead_end = None
        elif tool == "get_order_history":
            found = [_brief(d, d["restaurant_name"], None) for d in data["usuals"]]
            self.state.places |= {d["restaurant_id"]: d["restaurant_name"] for d in data["usuals"]}
        fresh = {d["dish_id"] for d in found}
        self.state.offered = found + [d for d in self.state.offered if d["dish_id"] not in fresh]
        if found:
            self._shown = found

    def _refuse(self, code: str, message: str) -> None:
        self._last = ToolResult(False, {"code": code, "message": message, "details": {}})

    async def _traced(self, name: str, args: dict[str, Any]) -> AsyncIterator[Event]:
        """Call a tool and report it. The result is left in `self._last`."""
        started = time.perf_counter()
        self._tool_calls += 1
        call_id = self._tool_calls
        yield {"type": "tool_call", "id": call_id, "name": name, "args": args}
        self._last = await self.box.call(name, args)
        yield {
            "type": "tool_result",
            "id": call_id,
            "ok": self._last.ok,
            "summary": _summary(name, self._last),
            "ms": round((time.perf_counter() - started) * 1000),
        }


def _brief(dish: dict[str, Any], restaurant: str, cuisine: str | None) -> dict[str, Any]:
    return {
        "dish_id": dish["dish_id"],
        "name": dish["name"],
        "price": dish["price"],
        "restaurant": restaurant,
        "cuisine": cuisine,
    }


def _one_question(text: str) -> str:
    """Keep the first question only, however many the model wrote."""
    head, mark, _ = text.partition("?")
    return head + mark if mark else (text or replies.OUT_OF_STEPS)


def _assistant_message(completion: Completion) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": completion.text or None,
        "tool_calls": [
            {
                "id": c.id,
                "type": "function",
                # Echo valid JSON even if the model sent garbage: some providers reject it.
                "function": {"name": c.name, "arguments": json.dumps(c.parsed() or {})},
                **({"extra_content": c.extra_content} if c.extra_content else {}),
            }
            for c in completion.tool_calls
        ],
    }


def _summary(name: str, result: ToolResult) -> str:
    """One readable line for the trace shown in the chat."""
    d = result.data
    if not result.ok:
        return str(d["message"])[:200]
    match name:
        case "search_restaurants":
            return f"{d['total_matching_dishes']} matching dishes"
        case "get_menu":
            return f"{len(d['dishes'])} dishes at {d['restaurant']['name']}"
        case "add_to_cart" | "update_cart_item":
            return f"Cart: {sum(i['quantity'] for i in d['items'])} items, ₹{d['total']}"
        case "preview_order":
            return f"₹{d['total']}, about {d['eta_minutes']} min"
        case "place_order" | "track_order" | "cancel_order":
            return f"Order is {d['status'].replace('_', ' ').lower()}"
        case "get_order_history":
            return f"{len(d['recent_orders'])} recent orders"
        case _:
            return "Done"
