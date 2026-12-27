"""Starter ideas by time of day, limited to cuisines open in the user's city."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from twiggy.models import Restaurant, User
from twiggy.services.catalog import IST, is_accepting_orders

# (first hour, period, cuisines in order of fit)
_PERIODS = (
    (5, "breakfast", ("South Indian", "Healthy", "North Indian")),
    (11, "lunch", ("Biryani", "North Indian", "Healthy", "South Indian")),
    (16, "snack", ("Street Food", "Desserts", "South Indian")),
    (19, "dinner", ("North Indian", "Biryani", "Chinese", "Seafood", "South Indian")),
    (23, "late-night bite", ("Street Food", "Biryani", "Desserts", "Chinese")),
)
_NEVER_FOR = {"Seafood": {"veg", "jain", "eggetarian"}}


def period(now: datetime | None = None) -> tuple[str, tuple[str, ...]]:
    hour = (now or datetime.now(IST)).hour
    _, name, cuisines = next((p for p in reversed(_PERIODS) if hour >= p[0]), _PERIODS[-1])
    return name, cuisines


def ideas(db: Session, user: User, now: datetime | None = None) -> tuple[str, list[str]]:
    """The meal period and up to three fitting cuisines."""
    name, preferred = period(now)
    rows = db.scalars(select(Restaurant).where(Restaurant.city == user.city))
    available = {r.cuisine for r in rows if is_accepting_orders(r)}
    fits = [
        c for c in preferred if c in available and user.diet not in _NEVER_FOR.get(c, frozenset())
    ]
    return name, fits[:3]
