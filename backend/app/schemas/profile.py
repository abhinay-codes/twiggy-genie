"""Pydantic v2 request and response schemas for user profile APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProfileDiet = Literal["veg", "jain", "eggetarian", "nonveg"]


def _validate_non_blank_city(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("city must not be blank.")
    return cleaned


def _validate_optional_email(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if "@" not in cleaned or cleaned.startswith("@") or cleaned.endswith("@"):
        raise ValueError("email must be a valid email address.")
    if " " in cleaned:
        raise ValueError("email must not contain spaces.")
    return cleaned


class _ProfileFieldsBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: ProfileDiet
    allergens: list[str] = Field(
        default_factory=list,
        description="Canonical allergen codes excluded by this user.",
    )
    city: str = Field(..., min_length=1, max_length=80)
    budget: float | None = Field(
        default=None,
        gt=0,
        le=99_999_999.99,
        description="Optional positive INR budget cap; null means unlimited.",
    )
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    delivery_lng: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("city")
    @classmethod
    def check_city(cls, value: str) -> str:
        return _validate_non_blank_city(value)

    @model_validator(mode="after")
    def check_coord_pair(self) -> _ProfileFieldsBase:
        if (self.delivery_lat is None) != (self.delivery_lng is None):
            raise ValueError("delivery_lat and delivery_lng must both be provided or both omitted.")
        return self


class ProfileCreateRequest(_ProfileFieldsBase):
    """Request payload for `POST /api/profiles`.

    Temporary pre-auth behavior: creates an `eval_user` account (`password_hash=None`).
    Does not accept `user_id`, `role`, `is_eval_user`, or `password_hash`.
    """

    email: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str | None) -> str | None:
        return _validate_optional_email(value)


class ProfileUpdateRequest(_ProfileFieldsBase):
    """Request payload for `PUT /api/profiles/{user_id}`."""


class ProfileResponse(BaseModel):
    """Safe public representation of a user profile (never exposes password or token hashes)."""

    user_id: UUID
    email: str | None = None
    diet: ProfileDiet
    jain_required: bool = Field(
        ...,
        description="True when diet='jain' (maps to veg_type='veg' AND jain_friendly=true).",
    )
    allergens: list[str] = Field(
        default_factory=list,
        description="Sorted canonical allergen codes excluded independently of diet.",
    )
    city: str
    budget: float | None = None
    delivery_address: str | None = None
    delivery_lat: float | None = None
    delivery_lng: float | None = None
    updated_at: datetime
