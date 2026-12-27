"""Load the dataset. Idempotent: it runs safely on every start, and on several at once."""

import json

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from twiggy.config import get_settings
from twiggy.db import Base, get_engine
from twiggy.models import Dish, Restaurant


def init_db() -> None:
    with get_engine().begin() as connection:
        if connection.dialect.name == "postgresql":  # one starting instance at a time
            connection.execute(text("select pg_advisory_xact_lock(846209)"))
        Base.metadata.create_all(connection)
        with Session(connection) as db:
            _load(db)
            db.flush()


def _load(db: Session) -> None:
    if db.scalar(select(func.count()).select_from(Dish)):
        return
    data = get_settings().data_dir
    restaurants = json.loads((data / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data / "dishes.json").read_text(encoding="utf-8"))
    db.add_all(Restaurant(**row) for row in restaurants)
    db.flush()
    db.add_all(Dish(**row) for row in dishes)
