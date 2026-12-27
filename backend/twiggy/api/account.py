"""Sign-up, login, profile, MCP tokens and the eval-token contract."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import select

from twiggy.api.deps import SESSION_COOKIE, AccountOwner, Authed, CurrentUser, Db
from twiggy.config import get_settings
from twiggy.db import utcnow
from twiggy.domain.allergens import KNOWN
from twiggy.domain.errors import DomainError
from twiggy.domain.geo import CITIES
from twiggy.domain.guardrails import Diet
from twiggy.models import ApiToken, User
from twiggy.services import auth

router = APIRouter(prefix="/api")


def _diet(value: Any) -> Any:
    """Accept the spellings people use: 'non-veg', 'Vegetarian', 'eggitarian'."""
    if not isinstance(value, str):
        return value
    key = value.lower().replace("-", "").replace("_", "").replace(" ", "")
    aliases = {"vegetarian": "veg", "nonvegetarian": "nonveg", "eggitarian": "eggetarian"}
    return aliases.get(key, key)


DietField = Annotated[Diet, BeforeValidator(_diet)]
Allergens = Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=20)]


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    diet: DietField
    allergens: Allergens = []
    budget: int | None = Field(None, gt=0, le=100_000)
    address: str = Field(min_length=3, max_length=120)
    city: str
    locality: str | None = None


class SignupIn(ProfileIn):
    email: str = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    email: str
    password: str = Field(max_length=128)


class ProfileOut(BaseModel):
    name: str
    email: str | None
    diet: Diet
    allergens: list[str]
    budget: int | None
    address: str
    city: str


def _profile(user: User) -> ProfileOut:
    return ProfileOut.model_validate(user, from_attributes=True)


def _start_session(db: Db, user: User, response: Response) -> ProfileOut:
    s = get_settings()
    response.set_cookie(
        SESSION_COOKIE,
        auth.issue_token(db, user, "session"),
        max_age=s.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=s.public_url.startswith("https://"),
    )
    return _profile(user)


@router.post("/auth/signup", status_code=201)
def signup(body: SignupIn, db: Db, response: Response) -> ProfileOut:
    user = User(name=body.name.strip())
    auth.set_profile(user, **body.model_dump(exclude={"name", "email", "password"}))
    auth.signup(db, email=body.email, password=body.password, user=user)
    return _start_session(db, user, response)


@router.post("/auth/login")
def login(body: LoginIn, db: Db, response: Response) -> ProfileOut:
    return _start_session(db, auth.login(db, body.email, body.password), response)


@router.post("/auth/logout", status_code=204)
def logout(caller: Authed, db: Db, response: Response) -> None:
    auth.revoke(db, caller.user_id, caller.token_id)
    response.delete_cookie(SESSION_COOKIE)


@router.get("/me")
def me(user: CurrentUser) -> ProfileOut:
    return _profile(user)


@router.put("/me")
def update_me(body: ProfileIn, user: AccountOwner) -> ProfileOut:
    user.name = body.name.strip()
    auth.set_profile(user, **body.model_dump(exclude={"name"}))
    return _profile(user)


@router.get("/options")
def options() -> dict[str, Any]:
    """Choices for the profile form."""
    return {"cities": {c: list(spots) for c, spots in CITIES.items()}, "allergens": KNOWN}


class TokenIn(BaseModel):
    label: str = Field("MCP client", max_length=60)


class TokenInfo(BaseModel):
    id: str
    label: str
    created_at: datetime
    expires_at: datetime


class NewToken(TokenInfo):
    token: str = Field(description="Shown once. Only a hash is stored.")


@router.get("/tokens")
def list_tokens(user: AccountOwner, db: Db) -> list[TokenInfo]:
    rows = db.scalars(
        select(ApiToken)
        .where(
            ApiToken.user_id == user.id,
            ApiToken.kind == "mcp",
            ApiToken.revoked_at.is_(None),
            ApiToken.expires_at > utcnow(),
        )
        .order_by(ApiToken.created_at.desc())
    )
    return [TokenInfo.model_validate(r, from_attributes=True) for r in rows]


@router.post("/tokens", status_code=201)
def create_token(body: TokenIn, user: AccountOwner, db: Db) -> NewToken:
    token = auth.issue_token(db, user, "mcp", body.label)
    db.flush()
    row = auth.authenticate(db, token)
    assert row is not None  # noqa: S101  issued two lines up
    return NewToken(
        id=row.id,
        label=row.label,
        created_at=row.created_at,
        expires_at=row.expires_at,
        token=token,
    )


@router.delete("/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str, user: AccountOwner, db: Db) -> None:
    auth.revoke(db, user.id, token_id)


class EvalProfile(BaseModel):
    diet: DietField = "nonveg"
    allergens: Allergens = []
    city: str = "Bengaluru"
    budget: int | None = Field(None, gt=0)


class EvalToken(BaseModel):
    token: str


@router.post("/eval/token")
def eval_token(body: EvalProfile, db: Db) -> EvalToken:
    """Create a fresh user with this profile and return its bearer token (test contract)."""
    if not get_settings().eval_token_enabled:
        raise DomainError("DISABLED", "Eval tokens are disabled here.", status=404)
    user = User(name="Eval user")
    auth.set_profile(user, address="Eval address", locality=None, **body.model_dump())
    db.add(user)
    db.flush()
    return EvalToken(token=auth.issue_token(db, user, "eval"))
