"""Pydantic v2 schemas and identity dataclasses for authentication and token APIs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.core.security import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from app.schemas.profile import (
    ProfileDiet,
    _ProfileFieldsBase,
    _validate_non_blank_city,
    _validate_optional_email,
)


class RegisterRequest(BaseModel):
    """Request body for `POST /api/auth/register`.

    Strictly forbids client-supplied `user_id`, `role`, `is_eval_user`,
    `is_active`, `password_hash`, or `token_scope`.
    """

    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(
        ...,
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        repr=False,
    )
    city: str = Field(..., min_length=1, max_length=80)
    diet: ProfileDiet = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    budget: float | None = Field(default=None, gt=0, le=99_999_999.99)
    delivery_address: str | None = Field(default=None, max_length=500)
    delivery_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    delivery_lng: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        cleaned = _validate_optional_email(value)
        if cleaned is None:
            raise ValueError("email must not be blank.")
        return cleaned

    @field_validator("city")
    @classmethod
    def check_city(cls, value: str) -> str:
        return _validate_non_blank_city(value)

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("password is invalid.")
        return value


class LoginRequest(BaseModel):
    """Request body for `POST /api/auth/login`."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=MAX_PASSWORD_LENGTH, repr=False)

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str) -> str:
        cleaned = _validate_optional_email(value)
        if cleaned is None:
            raise ValueError("email must not be blank.")
        return cleaned


class AuthTokenResponse(BaseModel):
    """Response returned once upon registration or login (`token_scope='api'`).

    Never exposes `password_hash`, `token_hash`, or internal user flags.
    """

    access_token: str = Field(..., repr=False)
    token_type: Literal["bearer"] = "bearer"
    user_id: UUID
    token_scope: Literal["api"] = "api"
    expires_at: datetime


class LogoutAllResponse(BaseModel):
    """Response returned when all active `api` tokens for the caller are revoked."""

    status: Literal["revoked"] = "revoked"
    revoked_count: int = Field(..., ge=0)


class ChangePasswordRequest(BaseModel):
    """Request body for `POST /api/auth/change-password`.

    Strictly forbids client-supplied `user_id` or privilege fields and hides
    passwords from Pydantic `repr()`.
    """

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        ...,
        min_length=1,
        max_length=MAX_PASSWORD_LENGTH,
        repr=False,
    )
    new_password: str = Field(
        ...,
        min_length=MIN_PASSWORD_LENGTH,
        max_length=MAX_PASSWORD_LENGTH,
        repr=False,
    )

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("new_password is invalid.")
        return value


class ChangePasswordResponse(BaseModel):
    """Response returned after a successful password change (current token stays active)."""

    status: Literal["password_changed"] = "password_changed"
    revoked_other_tokens: int = Field(..., ge=0)


class EvalTokenRequest(_ProfileFieldsBase):
    """Request body for `POST /api/eval/token` (challenge profile fields)."""


class EvalTokenResponse(BaseModel):
    """Response returned once when an evaluation bearer token is issued.

    Exposes both `token` (exact challenge contract) and `access_token`
    (OAuth/Phase 3.4 compatibility alias) with the identical bearer value.
    """

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user_id: UUID
    token_scope: Literal["eval"] = "eval"
    expires_at: datetime

    @computed_field
    @property
    def token(self) -> str:
        return self.access_token


class TokenRevokeResponse(BaseModel):
    """Response returned when the caller revokes their active bearer token."""

    status: Literal["revoked"] = "revoked"
    token_id: UUID
    revoked_at: datetime


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified caller identity derived strictly from a valid bearer token."""

    user_id: UUID
    token_id: UUID
    role: str
    is_eval_user: bool
    token_scope: str
    expires_at: datetime
