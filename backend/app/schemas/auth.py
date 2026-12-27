"""Pydantic v2 schemas and identity dataclasses for authentication and token APIs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.profile import _ProfileFieldsBase


class EvalTokenRequest(_ProfileFieldsBase):
    """Request body for `POST /api/eval/token` (challenge profile fields)."""


class EvalTokenResponse(BaseModel):
    """Response returned once when an evaluation bearer token is issued."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user_id: UUID
    token_scope: Literal["eval"] = "eval"
    expires_at: datetime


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
