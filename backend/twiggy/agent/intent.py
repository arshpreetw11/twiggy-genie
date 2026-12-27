"""What a message says, read in code: yes or no, stated limits, and whether it can be acted on.

These decisions carry money or safety, so they do not depend on a model's judgement. Everything
else (which dish, which edit, how to phrase it) is left to the model.
"""

import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from twiggy.domain.allergens import ALIASES, normalize


class Move(Enum):
    PLACE = "place"  # a clear yes to the preview on screen
    DECLINE = "decline"  # a clear no to it
    REPEAT = "repeat"  # "ok", "hmm": not clear enough to spend money on
    RAISE = "raise"  # agrees to go over a limit they stated earlier
    ASK = "ask"  # nothing to search for, or an edit with nothing to edit
    ACT = "act"  # hand over to the model


_YES = set(
    (
        "yes y yeah yep yup sure confirm confirmed proceed haan han haanji ha हाँ हां जी kardo krdo"
    ).split()
)
_YES_PHRASES = re.compile(
    r"\b(go ahead|do it|place (it|the order|order)|order it|kar do|book it)\b"
)
_NO = set("no nope nah nahi nahin cancel stop dont mat ruko wait नहीं never".split())
_SOFT = set("ok okay okey k fine cool great alright hmm thik theek accha acha done".split())
_POLITE = set(
    (
        "please pls thanks thank you ji hai it the that this order now place go ahead do kar "
        "karo krdo so for me bhai yaar absolutely definitely looks good perfect"
    ).split()
)

# If nothing is left after removing these, the message names nothing to search for.
_FILLER = set(
    (
        "a an the i im am me my we us you can could would will want wanna need like get give "
        "order find show bring send some something anything whatever nice good tasty yummy "
        "great best food eat eating meal hungry starving please pls hi hello hey genie now "
        "today tonight quick to for of and just really very so feeling feel mood in on let "
        "lets have having bhai yaar kuch mujhe khana khane ka ki ke hai bhook lagi chahiye do "
        "de dena accha acha achha mangao manga order karo kar suggest recommend surprise "
        "dinner lunch breakfast snack"
    ).split()
)
_LIMIT_WORDS = set(
    (
        "up upto under below less than within max maximum budget at most not more be make it is "
        "can go raise increase then rs inr rupees rupaye bucks each per person tak andar se kam "
        "min mins minute minutes hour hours half also even if wait chalega"
    ).split()
)
_NUMBERS = {
    w: n for n, w in enumerate("zero one two three four five six seven eight nine ten".split())
}
_COUNT = "|".join(w for w, n in _NUMBERS.items() if n >= 2)
_FOR_PEOPLE = re.compile(
    rf"\bfor ({_COUNT}|[2-9]|10)\b"
    r"(?=\s*(?:people|persons?|of us|friends|adults|$|[.,!?]|and\b|under\b))"
)
_STATES_QUANTITY = re.compile(rf"\b(one|an? single|1|{_COUNT}|\d+)\s*(x|plates?|portions?)\b")
_REFERS_BACK = re.compile(
    r"\b(make (it|that|them)|double (it|that)|(one|two) more( of)?|same again|swap|replace"
    r"|remove|instead of|change (it|that|the)|usko|isko|hata ?do|badal ?do)\b"
)

_REMOVES = re.compile(
    r"\b(remove|delete|take (it|that|them|off|out)|take the .+ (off|out)|drop the"
    r"|(clear|empty) (the |my )?cart|hata ?(do|dijiye)|nikal ?(do|dijiye))\b"
)
_ALSO_WANTS = re.compile(
    r"\b(and|then|add|get|give|order|want|need|instead|replace|swap|with|for|but|aur|phir"
    r"|uski jagah|badle|chahiye|mangao)\b"
)

_MONEY = r"(?:₹|rs\.?|inr)?\s*(\d[\d,]{1,6})\s*(?:₹|/-|rs\.?|rupees?|rupaye|bucks)?"
_NOT_TIME = r"(?!\s*(?:min|mins|minutes?|hours?|hrs?|km)\b)(?!\d)"
_BUDGET = [
    re.compile(
        r"(?:under|below|less than|within|max(?:imum)?|up ?to|at most|not more than|cheaper than"
        r"|budget(?: is| of)?|no more than)\s*" + _MONEY + _NOT_TIME
    ),
    re.compile(_MONEY + r"\s*(?:se kam|ke andar|ke neeche|ke under|tak\b|max\b|budget)"),
]
_EACH = re.compile(r"\b(each|per (person|head|plate|dish)|apiece)\b")
_TIME = re.compile(
    r"(?:in|within|under|max|less than|by|arrives? in)?\s*(\d{1,3})\s*"
    r"(min|mins|minutes?|hours?|hrs?)\b"
)
_HALF_HOUR = re.compile(r"\b(half an hour|aadhe ghante)\b")
_ONE_HOUR = re.compile(r"\b(an|ek|one) (hour|ghante)\b")

_ALLERGEN_WORDS = "|".join(
    sorted((re.escape(a.replace("_", " ")) for a in ALIASES), key=len, reverse=True)
)
_A = rf"({_ALLERGEN_WORDS})s?\b"
_AVOID = [
    re.compile(rf"\b(?:no|without|avoid|skip|bina|minus)\s+(?:any\s+)?{_A}"),
    re.compile(rf"\b{_A}[\s-]*free\b"),
    re.compile(rf"\b{_A}\s+(?:se\s+)?(?:allergy|allergic|nahi|nahin|mat)\b"),
]
_ALLERGIC_TO = re.compile(r"(?<!not )\ballerg(?:ic|y|ies)\s+(?:to|hai|:)?\s*([a-z ,&-]+)")
_JAIN = re.compile(r"\bjain\b")
_VEG = re.compile(
    r"(?<!non)(?<!non[ -])(?<!not )(?<!not a )"
    r"\b(vegetarian|pure veg|veg only|only veg|shakahari)\b"
)
_DELEGATES = re.compile(
    r"\b(any (one|of)|anything|whatever|whichever|you (choose|pick|decide)|up to you|surprise me"
    r"|your (choice|pick)|koi bhi|kuch bhi|aap hi)\b"
)
# Words that make it a different dish. Leaving one out of a search hides why it is unavailable.
_MAIN_INGREDIENTS = set(
    "egg anda chicken murgh mutton lamb fish prawn prawns shrimp crab paneer mushroom tofu".split()
)
_WITHOUT = set("no not without skip avoid minus bina".split())
_BROWSES = re.compile(
    r"\?|\b(what|which|show|list|see|compare|options|menu|tell me|suggest|recommend me"
    r"|how (much|many|long|spicy)|do you have|(is|are) there"
    r"|kya|kaun|kaunsa|kitna|kitne|dikhao|dikha do|batao|bata do)\b"
)


@dataclass
class Limits:
    """Limits the user stated in this conversation. The harness adds them to every tool call."""

    max_total: int | None = None
    max_each: int | None = None
    max_eta_minutes: int | None = None
    diet: str | None = None
    exclude_allergens: list[str] = field(default_factory=list)

    def merge(self, newer: "Limits") -> "Limits":
        """Later budgets and times replace earlier ones. Restrictions only accumulate."""
        budget_restated = newer.max_total is not None or newer.max_each is not None
        return Limits(
            max_total=newer.max_total if budget_restated else self.max_total,
            max_each=newer.max_each if budget_restated else self.max_each,
            max_eta_minutes=newer.max_eta_minutes or self.max_eta_minutes,
            diet="jain" if "jain" in (self.diet, newer.diet) else newer.diet or self.diet,
            exclude_allergens=sorted({*self.exclude_allergens, *newer.exclude_allergens}),
        )

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v}


def _clean(text: str) -> str:
    return text.lower().replace("’", "'").replace("don't", "dont").replace("i'm", "im")


def words(text: str) -> list[str]:
    # Python's \w leaves out Devanagari vowel signs, which would split "हाँ" apart.
    return re.findall(r"[\w\u0900-\u097F]+", _clean(text))


def read_limits(message: str) -> Limits:
    """Pull budgets, delivery times, allergens and diets out of English or Hinglish text."""
    text = _clean(message)
    found = Limits()

    if times := [(int(n), unit) for n, unit in _TIME.findall(text)]:
        n, unit = times[-1]
        found.max_eta_minutes = n * 60 if unit.startswith("h") else n
    elif _HALF_HOUR.search(text):
        found.max_eta_minutes = 30
    elif _ONE_HOUR.search(text):
        found.max_eta_minutes = 60

    for pattern in _BUDGET:
        if match := pattern.search(text):
            amount = int(match.group(1).replace(",", ""))
            if _EACH.search(text):
                found.max_each = amount
            else:
                found.max_total = amount
            break

    avoid = [m if isinstance(m, str) else m[0] for p in _AVOID for m in p.findall(text)]
    for listed in _ALLERGIC_TO.findall(text):
        avoid += re.findall(rf"\b{_A}", listed)
    found.exclude_allergens = normalize(avoid)

    if _JAIN.search(text):
        found.diet = "jain"
    elif _VEG.search(text):
        found.diet = "veg"
    return found


def serves(message: str) -> int | None:
    """2 for "chicken biryani for two". None if no head count, or a quantity, is given."""
    text = _clean(message)
    match = _FOR_PEOPLE.search(text)
    if not match or _STATES_QUANTITY.search(text):
        return None
    return _NUMBERS.get(match[1]) or int(match[1])


def is_hinglish(message: str) -> bool:
    markers = set(
        (
            "mujhe chahiye kuch bhai haan nahi hai karo kardo mangao mera meri aur mein andar kam "
            "khana bhook teekha kya bina accha acha theek yaar rupaye"
        ).split()
    )
    found = set(words(message))
    return len(found & markers) >= 2 or bool(found & markers and len(found) <= 3)


def _is_yes(message: str) -> bool:
    """Yes and nothing but yes. "Yes but make it two" is an edit, not consent."""
    said = set(words(message))
    affirmed = bool(said & _YES) or bool(_YES_PHRASES.search(" ".join(words(message))))
    return affirmed and said <= (_YES | _SOFT | _POLITE) - _NO - {"not"}


def _is_no(message: str) -> bool:
    said = set(words(message))
    return bool(said & _NO) and said <= _NO | _SOFT | _POLITE


def names_nothing(message: str) -> bool:
    """True for "something nice" or "I'm hungry": there is nothing to search on."""
    return read_limits(message) == Limits() and set(words(message)) <= _FILLER


def delegates(message: str) -> bool:
    """True for "you choose" or "any one": the user has handed the choice to the agent."""
    return bool(_DELEGATES.search(_clean(message)))


def with_main_ingredient(message: str, query: str) -> str:
    """Put back "egg" if the user said "egg fried rice" and the model searches "fried rice"."""
    said, asked = words(message), words(query)
    for i in range(1, len(said) - len(asked) + 1):
        if asked and said[i : i + len(asked)] == asked and said[i - 1] in _MAIN_INGREDIENTS:
            unwanted = i > 1 and said[i - 2] in _WITHOUT
            return query if unwanted else f"{said[i - 1]} {query}"
    return query


def is_browsing(message: str) -> bool:
    """True for "what biryanis do you have?": wants an answer, not something in the cart."""
    return bool(_BROWSES.search(_clean(message)))


def is_bare_reference(message: str) -> bool:
    """True for "make it two": an edit that names no dish of its own."""
    text = " ".join(words(message))
    if not _REFERS_BACK.search(text):
        return False
    rest = set(_REFERS_BACK.sub(" ", text).split()) - _FILLER - set(_NUMBERS)
    edits_existing = re.search(r"\b(swap|replace|remove|instead of|change|hata|badal)\b", text)
    return bool(edits_existing) or not {w for w in rest if not w.isdigit()}


def only_removes(message: str) -> bool:
    """True for "remove the idli", but not "remove the idli and add a dosa"."""
    text = " ".join(words(message))
    return bool(_REMOVES.search(text)) and not _ALSO_WANTS.search(text)


def only_changes_limits(message: str) -> bool:
    """True for "ok, up to 300 is fine": a new limit for the same request, and no new dish."""
    stated = read_limits(message)
    if not (stated.max_total or stated.max_each or stated.max_eta_minutes):
        return False
    rest = {w for w in words(message) if not w.isdigit()}
    return rest <= _FILLER | _SOFT | _YES | _POLITE | _LIMIT_WORDS


def decide(
    message: str,
    *,
    awaiting_yes: bool,
    cart_empty: bool,
    has_context: bool,
    awaiting_limit: bool = False,
) -> tuple[Move, str]:
    """Choose the move and say why. `has_context`: dishes or a question are already on the table."""
    if awaiting_yes:
        if _is_yes(message):
            return Move.PLACE, "clear yes to the preview"
        if _is_no(message):
            return Move.DECLINE, "clear no to the preview"
        if set(words(message)) <= _SOFT | _POLITE:
            return Move.REPEAT, "not a clear yes"
    if awaiting_limit:
        if (
            set(words(message)) <= _YES | _SOFT | _POLITE
        ):  # a preview still follows, so "ok" will do
            return Move.RAISE, "agrees to the higher limit"
        if _is_no(message):
            return Move.DECLINE, "keeps the limit"
    if cart_empty and not has_context:
        if is_bare_reference(message):
            return Move.ASK, "refers to something, but the cart is empty"
        if names_nothing(message):
            return Move.ASK, "names no dish, cuisine, taste or budget"
    return Move.ACT, "specific enough to act on"
