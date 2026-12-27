"""Preview, checkout and the order lifecycle.

Checkout protocol:

1. `preview` re-checks every rule and issues a confirmation id bound to a fingerprint of the cart.
2. `place` accepts only that id, once, before it expires, and only while the cart is unchanged.
3. Above the high-value threshold, `place` answers the first id with a second one instead of an
   order. Only the second id places it, so a large order always takes two separate yeses.
"""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session, joinedload, selectinload

from twiggy.config import get_settings
from twiggy.db import utcnow
from twiggy.domain import lifecycle
from twiggy.domain.allergens import unverifiable
from twiggy.domain.errors import DomainError
from twiggy.domain.guardrails import needs_second_confirmation
from twiggy.models import Cart, Confirmation, Dish, Order, OrderEvent, OrderItem, User
from twiggy.schemas import (
    HistoryOut,
    OrderEventOut,
    OrderLine,
    OrderOut,
    PreviewOut,
    UsualDish,
)
from twiggy.services import carts
from twiggy.services.catalog import (
    restrictions_for,
    sale_problems,
    travel_minutes_to,
    unverifiable_warning,
)


def _fingerprint(user: User, cart: Cart) -> str:
    """Everything the user agreed to: what, how many, at what price, delivered where."""
    lines = sorted((i.dish_id, i.quantity, i.dish.price) for i in cart.items)
    agreed = json.dumps([user.id, user.address, user.lat, user.lng, lines])
    return hashlib.sha256(agreed.encode()).hexdigest()


def _check_cart(user: User, cart: Cart) -> None:
    if not cart.items:
        raise DomainError("EMPTY_CART", "The cart is empty. Add a dish first.")
    limits = restrictions_for(user, cart)
    for item in cart.items:
        if problems := sale_problems(user, item.dish, limits):
            code, message = problems[0]
            raise DomainError(code, f"{message} Remove it to continue.", dish_id=item.dish_id)


def _new_confirmation(db: Session, user: User, cart: Cart, step: int) -> Confirmation:
    row = Confirmation(
        user_id=user.id,
        fingerprint=_fingerprint(user, cart),
        total=carts.total(cart),
        step=step,
        expires_at=utcnow() + timedelta(seconds=get_settings().confirmation_ttl_seconds),
    )
    db.add(row)
    db.flush()
    return row


def preview(
    db: Session,
    user: User,
    *,
    max_total: int | None = None,
    max_eta_minutes: int | None = None,
) -> PreviewOut:
    cart = carts.load(db, user, lock=True)
    _check_cart(user, cart)
    view = carts.render(user, cart)
    eta = view.eta_minutes or 0
    if max_total is not None and view.total > max_total:
        raise DomainError(
            "OVER_MAX_TOTAL",
            f"The cart is ₹{view.total}, over the ₹{max_total} limit the user set. "
            "Change the cart to fit.",
            total=view.total,
            max_total=max_total,
        )
    if max_eta_minutes is not None and eta > max_eta_minutes:
        raise DomainError(
            "TOO_SLOW",
            f"This would take about {eta} minutes, over the {max_eta_minutes} the user set.",
            eta_minutes=eta,
            max_eta_minutes=max_eta_minutes,
        )

    threshold = get_settings().high_value_threshold
    second = needs_second_confirmation(view.total, threshold)
    warnings = []
    if view.over_budget:
        warnings.append(f"₹{view.total} is over the user's default budget of ₹{user.budget}.")
    if second:
        warnings.append(f"Above ₹{threshold}: the user will be asked to confirm twice.")
    if unknown := unverifiable(restrictions_for(user, cart).allergens):
        warnings.append(unverifiable_warning(unknown))

    confirmation = _new_confirmation(db, user, cart, step=1)
    return PreviewOut(
        confirmation_id=confirmation.id,
        expires_at=confirmation.expires_at,
        restaurant_name=view.restaurant_name or "",
        items=view.items,
        total=view.total,
        eta_minutes=eta,
        delivery_address=user.address,
        budget=user.budget,
        over_budget=view.over_budget,
        requires_second_confirmation=second,
        warnings=warnings,
        next_step="Show this to the user and wait for an explicit yes before place_order.",
    )


def place(db: Session, user: User, confirmation_id: str) -> OrderOut | DomainError:
    """Place the previewed order.

    A high-value order's first attempt *returns* its error rather than raising it, because the
    second confirmation it hands out has to be committed.
    """
    cart = carts.load(db, user, lock=True)
    now = utcnow()
    row = db.get(Confirmation, confirmation_id.strip())
    if row is None or row.user_id != user.id:  # same answer for both: do not reveal other users'
        raise DomainError(
            "INVALID_CONFIRMATION",
            "Unknown confirmation id. Call preview_order, show the user, then use the id it gives.",
        )
    if row.consumed_at is not None:
        raise DomainError("CONFIRMATION_USED", "This confirmation id was already used.")
    if row.expires_at <= now:
        raise DomainError("CONFIRMATION_EXPIRED", "This confirmation expired. Preview again.")

    # Re-check everything: a restaurant may have closed, or the profile changed, since preview.
    _check_cart(user, cart)
    if row.fingerprint != _fingerprint(user, cart):
        raise DomainError("CART_CHANGED", "The cart or address changed. Preview again.")

    amount = carts.total(cart)
    if row.step == 1 and needs_second_confirmation(amount, get_settings().high_value_threshold):
        again = _new_confirmation(db, user, cart, step=2)
        return DomainError(
            "SECOND_CONFIRMATION_REQUIRED",
            f"Not placed yet. ₹{amount} is above ₹{get_settings().high_value_threshold}, so ask "
            "the user to confirm once more. Only if they agree, call place_order with the new "
            "confirmation_id below.",
            confirmation_id=again.id,
            total=amount,
        )

    # Atomic claim: of two concurrent calls with the same id, exactly one updates the row.
    claimed = db.execute(
        update(Confirmation)
        .where(Confirmation.id == row.id, Confirmation.consumed_at.is_(None))
        .values(consumed_at=now)
    )
    assert isinstance(claimed, CursorResult)  # noqa: S101
    if claimed.rowcount != 1:
        raise DomainError("CONFIRMATION_USED", "This confirmation id was already used.")

    order = _create_order(db, user, cart, row.id, amount, now)
    carts.clear(cart)
    db.flush()
    return render(order)


def _create_order(
    db: Session, user: User, cart: Cart, confirmation_id: str, amount: int, now: datetime
) -> Order:
    s = get_settings()
    restaurant = cart.items[0].dish.restaurant
    travel = travel_minutes_to(user, restaurant)
    prep = max(i.dish.prep_minutes for i in cart.items)
    order = Order(
        user_id=user.id,
        restaurant_id=restaurant.id,
        restaurant=restaurant,
        confirmation_id=confirmation_id,
        status="PLACED",
        total=amount,
        eta_minutes=prep + travel,
        address=user.address,
        placed_at=now,
        schedule=lifecycle.build_schedule(
            now,
            prep,
            travel,
            accept_seconds=s.sim_accept_seconds,
            prepare_seconds=s.sim_prepare_seconds,
            seconds_per_minute=s.sim_seconds_per_minute,
        ),
        items=[
            OrderItem(
                dish_id=i.dish_id, name=i.dish.name, unit_price=i.dish.price, quantity=i.quantity
            )
            for i in cart.items
        ],
        events=[OrderEvent(status="PLACED", at=now)],
    )
    db.add(order)
    db.flush()
    return order


def advance(db: Session, order: Order, now: datetime) -> bool:
    """Apply every transition that is due. Safe to call from the ticker and from reads at once."""
    moved = lost_race = False
    for status, at in lifecycle.due_transitions(order.status, order.schedule, now):
        won = db.execute(
            update(Order)
            .where(Order.id == order.id, Order.status == order.status)
            .values(status=status)
            .execution_options(synchronize_session=False)
        )
        assert isinstance(won, CursorResult)  # noqa: S101
        if won.rowcount != 1:  # someone else advanced or cancelled it first
            lost_race = True
            break
        db.add(OrderEvent(order_id=order.id, status=status, at=at))
        db.flush()
        db.refresh(order)
        moved = True
    if lost_race:
        db.refresh(order)
    if moved or lost_race:
        db.expire(order, ["events"])
    return moved


def tick(db: Session) -> int:
    """One simulator step over all active orders."""
    now = utcnow()
    active = db.scalars(select(Order).where(Order.status.in_(lifecycle.ACTIVE))).all()
    return sum(advance(db, order, now) for order in active)


_WITH_DETAILS = (
    joinedload(Order.restaurant),
    selectinload(Order.items),
    selectinload(Order.events),
)


def _latest(db: Session, user: User, *, statuses: tuple[str, ...] | None = None) -> list[Order]:
    query = select(Order).where(Order.user_id == user.id).options(*_WITH_DETAILS)
    if statuses:
        query = query.where(Order.status.in_(statuses))
    return list(db.scalars(query.order_by(Order.placed_at.desc()).limit(20)))


def find(db: Session, user: User, order_id: str | None) -> Order:
    """A given order, or the most recent one. Other users' orders look like missing ones."""
    if order_id is None:
        recent = _latest(db, user)
        if not recent:
            raise DomainError("NO_ORDERS", "There are no orders yet.", status=404)
        order = recent[0]
    else:
        row = db.get(Order, order_id.strip(), options=_WITH_DETAILS)
        if row is None or row.user_id != user.id:
            raise DomainError("ORDER_NOT_FOUND", f"No order with id {order_id}.", status=404)
        order = row
    advance(db, order, utcnow())
    return order


def cancel(db: Session, user: User, order_id: str | None) -> OrderOut:
    if order_id is None:
        active = _latest(db, user, statuses=lifecycle.ACTIVE)
        if len(active) > 1:
            raise DomainError(
                "WHICH_ORDER",
                "There are several active orders. Ask which one to cancel.",
                order_ids=[o.id for o in active],
            )
        order = find(db, user, active[0].id if active else None)
    else:
        order = find(db, user, order_id)
    now = utcnow()
    done = db.execute(
        update(Order)
        .where(Order.id == order.id, Order.status.in_(lifecycle.CANCELLABLE))
        .values(status=lifecycle.CANCELLED)
        .execution_options(synchronize_session=False)
    )
    assert isinstance(done, CursorResult)  # noqa: S101
    if done.rowcount != 1:
        raise DomainError(
            "NOT_CANCELLABLE",
            f"The order is {order.status}. It can be cancelled only before cooking starts.",
            status_now=order.status,
        )
    db.add(OrderEvent(order_id=order.id, status=lifecycle.CANCELLED, at=now))
    db.flush()
    db.refresh(order)
    db.expire(order, ["events"])
    return render(order)


def render(order: Order) -> OrderOut:
    return OrderOut(
        order_id=order.id,
        status=order.status,  # type: ignore[arg-type]
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant.name,
        items=[
            OrderLine(dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity)
            for i in order.items
        ],
        total=order.total,
        delivery_address=order.address,
        eta_minutes=order.eta_minutes,
        placed_at=order.placed_at,
        cancellable=order.status in lifecycle.CANCELLABLE,
        events=[OrderEventOut(status=e.status, at=e.at) for e in order.events],  # type: ignore[arg-type]
    )


def history(db: Session, user: User, restaurant: str | None = None, limit: int = 5) -> HistoryOut:
    """Past orders and the dishes ordered most often, optionally at one restaurant."""
    past = [o for o in _latest(db, user) if o.status != lifecycle.CANCELLED]
    if restaurant:
        wanted = restaurant.lower().removesuffix("'s")
        past = [
            o
            for o in past
            if wanted in o.restaurant.name.lower() or wanted == o.restaurant_id.lower()
        ]
    times: Counter[str] = Counter()
    quantities: dict[str, list[int]] = defaultdict(list)
    for order in past:
        for item in order.items:
            times[item.dish_id] += 1
            quantities[item.dish_id].append(item.quantity)

    usuals = []
    limits = restrictions_for(user)
    for dish_id, count in times.most_common(limit):
        dish = db.get_one(Dish, dish_id, options=[joinedload(Dish.restaurant)])
        problems = [message for _, message in sale_problems(user, dish, limits)]
        usuals.append(
            UsualDish(
                dish_id=dish.id,
                name=dish.name,
                restaurant_id=dish.restaurant_id,
                restaurant_name=dish.restaurant.name,
                price=dish.price,
                times_ordered=count,
                usual_quantity=Counter(quantities[dish_id]).most_common(1)[0][0],
                orderable=not problems,
                blocked_reasons=problems,
            )
        )
    return HistoryOut(usuals=usuals, recent_orders=[render(o) for o in past[:limit]])
