"""One cart per user, holding dishes from one restaurant at a time."""

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from twiggy.config import get_settings
from twiggy.db import utcnow
from twiggy.domain.allergens import normalize
from twiggy.domain.errors import DomainError
from twiggy.models import Cart, CartItem, Dish, User
from twiggy.schemas import CartLine, CartOut
from twiggy.services.catalog import get_dish, restrictions_for, sale_problems, travel_minutes_to


def load(db: Session, user: User, *, lock: bool = False) -> Cart:
    """The user's cart, created on first use. `lock` serialises concurrent writers (Postgres)."""
    query = (
        select(Cart)
        .where(Cart.user_id == user.id)
        .options(selectinload(Cart.items).joinedload(CartItem.dish).joinedload(Dish.restaurant))
        .execution_options(populate_existing=True)
    )
    cart = db.scalar(query.with_for_update() if lock else query)
    if cart is None:
        cart = Cart(user_id=user.id, extra_allergens=[], items=[])
        db.add(cart)
        db.flush()
    return cart


def add(
    db: Session,
    user: User,
    dish_id: str,
    quantity: int,
    *,
    replace_cart: bool = False,
    exclude_allergens: list[str] | None = None,
    diet: str | None = None,
) -> Cart:
    cart = load(db, user, lock=True)
    dish = get_dish(db, dish_id)

    # Restrictions stated with this order are checked now and remembered for later additions.
    limits = restrictions_for(user, cart).tightened(diet, exclude_allergens or [])
    if problems := sale_problems(user, dish, limits):
        code, message = problems[0]
        raise DomainError(
            code,
            f"{message} It was not added.",
            dish_id=dish.id,
            reasons=[message for _, message in problems],
        )

    if cart.items and cart.restaurant_id != dish.restaurant_id:
        if not replace_cart:
            current = cart.items[0].dish.restaurant.name
            raise DomainError(
                "DIFFERENT_RESTAURANT",
                f"The cart has dishes from {current}. One order comes from one restaurant. "
                "Ask the user, then pass replace_cart=true to start a new cart.",
                current_restaurant_id=cart.restaurant_id,
                dish_restaurant_id=dish.restaurant_id,
            )
        cart.items.clear()
        db.flush()

    line = next((i for i in cart.items if i.dish_id == dish.id), None)
    wanted = quantity + (line.quantity if line else 0)
    _check_quantity(wanted)
    if line:
        line.quantity = wanted
    else:
        cart.items.append(CartItem(dish_id=dish.id, dish=dish, quantity=quantity))
    cart.restaurant_id = dish.restaurant_id
    cart.extra_allergens = sorted({*cart.extra_allergens, *normalize(exclude_allergens or [])})
    if limits.diet != user.diet:
        cart.extra_diet = limits.diet
    cart.updated_at = utcnow()
    db.flush()
    return cart


def set_quantity(db: Session, user: User, dish_id: str, quantity: int) -> Cart:
    """Set an existing line to `quantity`. Zero removes it."""
    cart = load(db, user, lock=True)
    line = next((i for i in cart.items if i.dish_id == dish_id.strip().upper()), None)
    if line is None:
        raise DomainError("NOT_IN_CART", f"{dish_id} is not in the cart.", status=404)
    if quantity == 0:
        cart.items.remove(line)
        if not cart.items:
            clear(cart)
    else:
        _check_quantity(quantity)
        line.quantity = quantity
    cart.updated_at = utcnow()
    db.flush()
    return cart


def clear(cart: Cart) -> None:
    """Empty the cart and forget the restrictions stated for that order."""
    cart.items.clear()
    cart.restaurant_id = None
    cart.extra_allergens = []
    cart.extra_diet = None


def _check_quantity(quantity: int) -> None:
    limit = get_settings().max_quantity_per_dish
    if quantity > limit:
        raise DomainError("QUANTITY_LIMIT", f"At most {limit} of one dish per order.", status=422)


def total(cart: Cart) -> int:
    return sum(i.dish.price * i.quantity for i in cart.items)


def eta_minutes(user: User, cart: Cart) -> int | None:
    """Dishes cook in parallel, so the slowest one sets the prep time."""
    if not cart.items:
        return None
    prep = max(i.dish.prep_minutes for i in cart.items)
    return prep + travel_minutes_to(user, cart.items[0].dish.restaurant)


def render(user: User, cart: Cart) -> CartOut:
    limits = restrictions_for(user, cart)
    amount = total(cart)
    extras = [f"no {a.replace('_', ' ')}" for a in cart.extra_allergens]
    if cart.extra_diet:
        extras.append(cart.extra_diet)
    return CartOut(
        restaurant_id=cart.restaurant_id,
        restaurant_name=cart.items[0].dish.restaurant.name if cart.items else None,
        items=[
            CartLine(
                dish_id=i.dish_id,
                name=i.dish.name,
                unit_price=i.dish.price,
                quantity=i.quantity,
                line_total=i.dish.price * i.quantity,
                veg_type=i.dish.veg_type,  # type: ignore[arg-type]
                spice_level=i.dish.spice_level,
                allergens=i.dish.allergens,
                problems=[message for _, message in sale_problems(user, i.dish, limits)],
            )
            for i in cart.items
        ],
        total=amount,
        eta_minutes=eta_minutes(user, cart),
        budget=user.budget,
        over_budget=user.budget is not None and amount > user.budget,
        extra_restrictions=extras,
    )
