"""Pydantic request/response models for the REST API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from core.db.models import Address, User
from core.domain.allergens import unknown_allergens
from core.domain.diet import Diet, parse_diet


def _diet(value: str | Diet) -> Diet:
    return value if isinstance(value, Diet) else parse_diet(value)


DietIn = Annotated[str, AfterValidator(_diet)]
AllergenList = Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=20)]


class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    diet: DietIn | None = None
    allergens: AllergenList = []


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AddressIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str = Field(min_length=2, max_length=40)
    locality: str | None = Field(default=None, max_length=80)
    lat: float | None = None
    lng: float | None = None
    line: str = Field(default="", max_length=200)
    label: str = Field(default="Home", max_length=40)


class ProfileUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: DietIn | None = None
    allergens: AllergenList | None = None
    default_budget: float | None = Field(default=None, gt=0, description="rupees; null to leave unchanged")
    clear_budget: bool = False
    address: AddressIn | None = None


class AddressOut(BaseModel):
    label: str
    line: str
    city: str
    locality: str | None
    lat: float
    lng: float

    @classmethod
    def of(cls, a: Address) -> AddressOut:
        return cls(label=a.label, line=a.line, city=a.city, locality=a.locality, lat=a.lat, lng=a.lng)


class ProfileOut(BaseModel):
    email: str
    diet: Diet
    allergens: list[str]
    unknown_allergens: list[str]
    default_budget: float | None = Field(description="rupees")
    address: AddressOut | None
    is_eval: bool

    @classmethod
    def of(cls, u: User) -> ProfileOut:
        addr = u.default_address
        return cls(
            email=u.email,
            diet=u.diet,
            allergens=list(u.allergens),
            unknown_allergens=unknown_allergens(u.allergens),
            default_budget=u.default_budget_paise / 100 if u.default_budget_paise is not None else None,
            address=AddressOut.of(addr) if addr else None,
            is_eval=u.is_eval,
        )


class AuthOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    profile: ProfileOut


class TokenCreateIn(BaseModel):
    name: str = Field(default="mcp", min_length=1, max_length=80)


class TokenOut(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None


class TokenCreatedOut(TokenOut):
    token: str = Field(description="shown once; store it now")


class LocalityOut(BaseModel):
    city: str
    name: str
    lat: float
    lng: float


class EvalTokenIn(BaseModel):
    """Contract: {"diet", "allergens", "city", "budget"}. Unknown extra keys are ignored."""

    diet: DietIn
    allergens: AllergenList = []
    city: str = Field(min_length=2, max_length=40)
    budget: float | None = Field(default=None, gt=0, le=100_000, description="rupees")


class EvalTokenOut(BaseModel):
    token: str
