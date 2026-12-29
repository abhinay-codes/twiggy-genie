"""Pydantic v2 request and response schemas for the authenticated `/api/chat` endpoint."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatRequest(BaseModel):
    """Request body for `POST /api/chat` (never accepts `user_id` or tokens)."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=2000)
    conversation_id: UUID | None = Field(
        default=None,
        description="Optional existing conversation UUID owned by the authenticated user.",
    )

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message must not be blank.")
        return cleaned


class ChatResponse(BaseModel):
    """Structured response returned by `POST /api/chat` (non-streaming).

    Never contains bearer tokens, `confirmation_token`, or
    `high_value_confirmation_token`.
    """

    conversation_id: UUID
    response: str
    workflow_status: str
    intent: str | None = None
    needs_clarification: bool = False
    selected_restaurant: dict[str, Any] | None = None
    restaurants: list[dict[str, Any]] = Field(default_factory=list)
    dishes: list[dict[str, Any]] = Field(default_factory=list)
    cart: dict[str, Any] | None = None
    checkout_preview: dict[str, Any] | None = None
    pending_confirmation: dict[str, Any] | None = None
    order: dict[str, Any] | None = None
