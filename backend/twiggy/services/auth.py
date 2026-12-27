"""Accounts, profiles and bearer tokens."""

import hashlib
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from twiggy.config import get_settings
from twiggy.db import utcnow
from twiggy.domain.allergens import normalize
from twiggy.domain.errors import DomainError
from twiggy.domain.geo import CITIES, resolve_city
from twiggy.models import ApiToken, User

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

_MAX_FAILURES, _WINDOW_SECONDS = 8, 900
_failures: dict[str, deque[float]] = defaultdict(deque)


def _throttle(email: str) -> deque[float]:
    recent = _failures[email]
    while recent and recent[0] < time.monotonic() - _WINDOW_SECONDS:
        recent.popleft()
    if len(recent) >= _MAX_FAILURES:
        raise DomainError("TOO_MANY_ATTEMPTS", "Too many attempts. Try again later.", status=429)
    return recent


def _place(city: str, locality: str | None) -> tuple[str, float, float]:
    resolved = resolve_city(city)
    if resolved is None:
        raise DomainError(
            "UNKNOWN_CITY", f"Twiggy delivers in: {', '.join(CITIES)}.", status=422, city=city
        )
    spots = CITIES[resolved]
    if locality and locality not in spots:
        raise DomainError(
            "UNKNOWN_LOCALITY", f"Choose one of: {', '.join(spots)}.", status=422, locality=locality
        )
    lat, lng = spots[locality or "City centre"]
    return resolved, lat, lng


def set_profile(
    user: User,
    *,
    diet: str,
    allergens: list[str],
    budget: int | None,
    address: str,
    city: str,
    locality: str | None,
) -> None:
    user.city, user.lat, user.lng = _place(city, locality)
    parts = (address.strip(), locality, user.city)
    user.address = ", ".join(p for p in parts if p)
    user.diet, user.allergens, user.budget = diet, normalize(allergens), budget


def signup(db: Session, *, email: str, password: str, user: User) -> User:
    email = email.strip().lower()
    if not _EMAIL.fullmatch(email):
        raise DomainError("INVALID_EMAIL", "Enter a valid email address.", status=422)
    user.email, user.password_hash = email, _hasher.hash(password)
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        raise DomainError("EMAIL_TAKEN", "An account with this email exists.") from exc
    return user


def login(db: Session, email: str, password: str) -> User:
    email = email.strip().lower()
    recent = _throttle(email)
    user = db.scalar(select(User).where(User.email == email))
    try:
        # Unknown emails verify against a dummy hash so timing does not reveal which exist.
        _hasher.verify((user and user.password_hash) or _DUMMY_HASH, password)
    except VerificationError:
        user = None
    if user is None:
        recent.append(time.monotonic())
        raise DomainError("BAD_CREDENTIALS", "Wrong email or password.", status=401)
    _failures.pop(email, None)
    return user


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user: User, kind: str, label: str = "") -> str:
    s = get_settings()
    hours = {
        "session": s.session_ttl_hours,
        "mcp": s.mcp_token_ttl_hours,
        "eval": s.eval_token_ttl_hours,
    }[kind]
    token = f"twg_{kind}_{secrets.token_urlsafe(32)}"
    db.add(
        ApiToken(
            user_id=user.id,
            token_hash=_digest(token),
            kind=kind,
            label=label,
            expires_at=utcnow() + timedelta(hours=hours),
        )
    )
    return token


def authenticate(db: Session, token: str) -> ApiToken | None:
    row = db.scalar(select(ApiToken).where(ApiToken.token_hash == _digest(token)))
    if row is None or row.revoked_at is not None or row.expires_at <= utcnow():
        return None
    return row


def revoke(db: Session, user_id: str, token_id: str) -> None:
    row = db.get(ApiToken, token_id)
    if row is None or row.user_id != user_id:
        raise DomainError("TOKEN_NOT_FOUND", "No such token.", status=404)
    row.revoked_at = utcnow()
