"""Replies written by code. Totals, addresses and order ids are never left to a model."""

from typing import Any

Data = dict[str, Any]


def _items(items: list[Data]) -> str:
    return "\n".join(
        f"- {i['quantity']} × {i['name']}, ₹{i['unit_price'] * i['quantity']}" for i in items
    )


def preview(p: Data, hinglish: bool, lead: str = "") -> str:
    lines = [lead] if lead else []
    lines += [f"**{p['restaurant_name']}**", _items(p["items"])]
    lines.append(
        f"**Total ₹{p['total']}**, about {p['eta_minutes']} min, to {p['delivery_address']}."
    )
    if p["over_budget"]:
        lines.append(
            f"Dhyan dein: yeh aapke usual ₹{p['budget']} budget se zyada hai."
            if hinglish
            else f"Note: this is over your usual ₹{p['budget']} budget."
        )
    lines += [w for w in p["warnings"] if "do not label" in w]
    lines.append(
        "Order kar doon? **Haan** boliye, ya batayein kya badalna hai."
        if hinglish
        else "Shall I place it? Say **yes**, or tell me what to change."
    )
    return "\n\n".join(lines)


def look_again(error: Data, hinglish: bool) -> str:
    """Why a yes did not place the order. A fresh preview follows."""
    if error["code"] == "CONFIRMATION_EXPIRED":
        if hinglish:
            return "Kaafi time ho gaya, isliye ek baar phir dekh lijiye."
        return "That preview is more than a few minutes old, so please check it again."
    if error["code"] == "CART_CHANGED":
        if hinglish:
            return "Beech mein kuch badal gaya, isliye ek baar phir dekh lijiye."
        return "Something changed since that preview. Here's the order as it is now."
    return str(error["message"])


def second_confirmation(total: int, hinglish: bool) -> str:
    if hinglish:
        return f"Yeh bada order hai: **₹{total}** (₹2,000 se upar). Pakka order kar doon?"
    return f"This is a large order: **₹{total}**, above ₹2,000. Are you sure you want to place it?"


def placed(order: Data, hinglish: bool) -> str:
    head = "Order ho gaya!" if hinglish else "Order placed."
    tail = "Main yahin updates deta rahunga." if hinglish else "I'll post updates here."
    return (
        f"{head} {order['restaurant_name']} has your order for **₹{order['total']}**, "
        f"arriving in about {order['eta_minutes']} minutes.\n\n"
        f"Order id: `{order['order_id']}`. {tail}"
    )


def _join(parts: list[str], word: str) -> str:
    return f" {word} ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _why_not(search: Data, hinglish: bool) -> str:
    """The main reason a search found nothing, from the counts the search returned."""
    asked, blocked = search["applied_filters"], search["blocked"]
    city = asked["city"]
    what = asked.get("query") or asked.get("cuisine") or ("yeh" if hinglish else "that")
    if blocked["allergen"]:
        found = _join([a.replace("_", " ") for a in blocked["allergens_found"]], "and")
        if hinglish:
            return f"{what} mein {found} hai, jisse aapko allergy hai, isliye add nahi kiya."
        return f"I can't add {what}: it contains {found}, which you're avoiding."
    if blocked["diet"]:
        diet = {"veg": "vegetarian", "jain": "Jain"}.get(asked["diet"], asked["diet"])
        if hinglish:
            return f"{what} aapki {diet} diet mein nahi aata."
        return f"I can't add {what}: it doesn't fit your {diet} diet."
    if blocked["over_max_price"]:
        cheapest, cap = blocked["cheapest_price"], asked["max_price"]
        if hinglish:
            return f"₹{cap} ke andar {what} nahi mila. Sabse sasta ₹{cheapest} ka hai."
        return f"There's no {what} under ₹{cap}. The cheapest is ₹{cheapest}."
    if blocked["too_slow"]:
        fastest, limit = blocked["fastest_eta_minutes"], asked["max_eta_minutes"]
        if hinglish:
            return f"{what} {limit} minute mein nahi aa sakta. Kam se kam {fastest} minute lagenge."
        return f"No {what} can reach you in {limit} minutes. The fastest takes about {fastest}."
    if blocked["restaurant_closed"]:
        if hinglish:
            return f"{what} wala restaurant abhi band hai."
        return f"The only place with {what} is closed right now."
    if hinglish:
        return f"{city} mein abhi {what} nahi mil raha."
    return f"I couldn't find {what} in {city} right now."


def limit_to_raise(search: Data) -> Data | None:
    """The limit that would make the search succeed, if that is the only thing left to offer."""
    if search["alternatives"] or search["similar_restaurants"]:
        return None
    blocked = search["blocked"]
    if blocked["allergen"] or blocked["diet"]:
        return None
    if blocked["over_max_price"]:
        return {"max_total": blocked["cheapest_price"]}
    if blocked["too_slow"]:
        return {"max_eta_minutes": blocked["fastest_eta_minutes"]}
    return None


def nothing_fits(search: Data, hinglish: bool) -> str:
    """Why the request can't be met, and what could be ordered instead."""
    why = _why_not(search, hinglish)
    if options := search["alternatives"][:2]:
        listed = _join([f"{d['name']} for ₹{d['price']}" for d in options], "or")
        if hinglish:
            listed = _join([f"{d['name']} (₹{d['price']})" for d in options], "ya")
            return f"{why} Iske badle {listed} le sakte hain. Kaunsa chahiye?"
        which = "Would you like one of those?" if len(options) > 1 else "Would you like that?"
        return f"{why} I can get you {listed} instead. {which}"
    if places := search["similar_restaurants"]:
        names = [p.split(" (")[0] for p in places]
        listed = _join(names, "ya" if hinglish else "and")
        if len(names) == 1 and not hinglish:
            return f"{why} The closest name is {listed}. Would you like that one?"
        if hinglish:
            return f"{why} Milte-julte naam: {listed}. Inmein se koi chalega?"
        return f"{why} The closest names are {listed}. Would you like one of those?"
    if limit_to_raise(search):
        if hinglish:
            return f"{why} Limit badha doon, ya kuch aur dekhein?"
        return f"{why} Is that okay, or would you like something else?"
    cuisines = _join(search["cuisines_available"], "ya" if hinglish else "and")
    if hinglish:
        return f"{why} Yahan {cuisines} milta hai. Kya chahiye?"
    return f"{why} Near you there's {cuisines}. What would you like instead?"


def declined(hinglish: bool) -> str:
    if hinglish:
        return "Theek hai, order nahi kiya. Cart waisa hi hai. Kya badalna hai?"
    return "Okay, I haven't ordered anything. Your cart is still there. What would you change?"


def cart_emptied(hinglish: bool) -> str:
    if hinglish:
        return "Hata diya. Cart ab khaali hai. Kya mangwana hai?"
    return "Removed. Your cart is empty now. What would you like instead?"


def say_yes(total: int, hinglish: bool) -> str:
    if hinglish:
        return f"Bas pakka karne ke liye: ₹{total} ka order karne ke liye **haan** boliye."
    return f"Just to be sure, say **yes** and I'll place this ₹{total} order."


def ask_what(meal: str, cuisines: list[str], usual: str | None, hinglish: bool) -> str:
    choices = [f"your usual {usual}"] if usual else []
    choices += cuisines
    listed = ", ".join(choices[:-1]) + (" or " if len(choices) > 1 else "") + choices[-1]
    if hinglish:
        return f"Kya khane ka mann hai: {listed}, ya kuch aur?"
    return f"What are you in the mood for this {meal}: {listed}, or something else?"


def ask_nothing_to_edit(hinglish: bool) -> str:
    if hinglish:
        return "Aapka cart abhi khaali hai. Kya order karna hai?"
    return "Your cart is empty, so there's nothing to change yet. What would you like to order?"


def preview_failed(error: Data) -> str:
    return f"I couldn't get that order ready: {error['message']}"


def ask_to_raise(details: Data, hinglish: bool) -> str:
    if "max_total" in details:
        now, limit = f"₹{details['total']}", f"₹{details['max_total']}"
    else:
        now, limit = f"{details['eta_minutes']} min", f"{details['max_eta_minutes']} min"
    if hinglish:
        return f"Ab yeh {now} hai, aapki {limit} ki limit se zyada. {now} chalega?"
    return f"That comes to {now}, over the {limit} you set. Is {now} okay, or shall we change it?"


NOT_PLACED = "Nothing has been ordered yet. Say **yes** after a preview and I'll place it."
NO_MODEL = "I can't reach my language model right now. Your cart is safe. Please try again shortly."
OUT_OF_STEPS = "I couldn't work that out. Could you tell me the dish or cuisine you want?"
