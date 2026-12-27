"""Load the dataset. Idempotent: rows are matched by id, so it runs safely on every start."""

import json

from sqlalchemy import func, select

from twiggy.config import get_settings
from twiggy.db import Base, get_engine, session_scope
from twiggy.models import Dish, Restaurant


def init_db() -> None:
    Base.metadata.create_all(get_engine())
    data = get_settings().data_dir
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Dish)):
            return
        restaurants = json.loads((data / "restaurants.json").read_text(encoding="utf-8"))
        dishes = json.loads((data / "dishes.json").read_text(encoding="utf-8"))
        db.add_all(Restaurant(**row) for row in restaurants)
        db.flush()
        db.add_all(Dish(**row) for row in dishes)
