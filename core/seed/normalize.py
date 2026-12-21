"""Validate raw dataset rows (Pydantic) and map them to DB rows.

All dataset text is untrusted: it is validated, normalised and scanned, never executed.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from core.domain.allergens import normalize_allergens
from core.domain.hours import parse_open_hours
from core.domain.injection import scan

CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")


class RawRestaurant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1, max_length=120)
    city: Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
    cuisine: str = Field(min_length=1, max_length=40)
    description: str = Field(max_length=2000)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    rating: float = Field(ge=0, le=5)
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class RawDish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^D\d{4}$")
    restaurant_id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1, max_length=160)
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(gt=0, le=100_000)
    prep_minutes: int = Field(gt=0, le=180)
    rating: float = Field(ge=0, le=5)


def restaurant_row(r: RawRestaurant) -> dict[str, Any]:
    result = scan(r.description)
    return {
        "id": r.id,
        "name": r.name.strip(),
        "city": r.city,
        "lat": r.lat,
        "lng": r.lng,
        "cuisines": [r.cuisine.strip()],
        "rating": r.rating,
        "price_band": r.price_band,
        "is_open": r.is_open,
        "open_hours": parse_open_hours(r.open_hours),
        "description_raw": r.description,
        "description_safe": result.safe_text,
        "injection_flag": result.flagged,
        "injection_reasons": result.reasons,
    }


def dish_row(d: RawDish) -> dict[str, Any]:
    allergens = normalize_allergens(d.allergens)
    if d.jain_friendly and d.veg_type != "veg":
        raise ValueError(f"{d.id}: jain_friendly dish must be veg")
    return {
        "id": d.id,
        "restaurant_id": d.restaurant_id,
        "name": d.name.strip(),
        "veg_type": d.veg_type,
        "is_veg": d.veg_type == "veg",
        "contains_egg": d.veg_type == "egg" or "egg" in allergens,
        "jain_friendly": d.jain_friendly,
        "spice_level": d.spice_level,
        "allergens": allergens,
        "price_paise": d.price * 100,
        "prep_time_min": d.prep_minutes,
        "rating": d.rating,
        "available": True,
    }
