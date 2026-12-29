"""Deterministic confirmation verification and grounded order response formatting.

Security invariants:
- NEVER trusts an LLM-generated boolean (e.g. `user_confirmed=true`) as consent.
- Evaluates ONLY the raw authenticated user message (`HumanMessage.content`) from
  the current HTTP turn.
- Requires a separate subsequent turn after a preview was presented (`workflow_status`
  in `awaiting_order_confirm` / `awaiting_high_value_confirm`).
- Verifies exact binding between `pending_confirmation`, `checkout_preview`, and
  the authoritative `agent_pending_previews` database record.
- Never exposes bearer tokens or confirmation secrets.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Literal

from app.agent.prompts import neutralize_untrusted_text, sanitize_catalog_label
from app.agent.state import FORBIDDEN_STATE_KEYS
from app.core.constants import HIGH_VALUE_THRESHOLD
from app.core.utils import quantize_money

ConfirmationDecision = Literal["affirmative", "negative", "ambiguous"]

# Strict allowlist of explicit affirmative utterances (case-insensitive, stripped of punctuation).
_AFFIRMATIVE_RE = re.compile(
    r"^(?:"
    r"yes|"
    r"yes please|"
    r"yes confirm|"
    r"yes confirm(?: the)? order|"
    r"yes go ahead|"
    r"yes go ahead and place(?: the| my)? order|"
    r"yes place(?: the| my)? order|"
    r"confirm|"
    r"confirmed|"
    r"confirm(?: the| my)? order|"
    r"place(?: the| my)? order|"
    r"go ahead|"
    r"go ahead and place(?: the| my)? order"
    r")(?:\s+please)?$"
)

# Explicit negative / cancellation utterances rejecting a pending preview.
_NEGATIVE_RE = re.compile(
    r"^(?:"
    r"no|"
    r"no thanks|"
    r"no thank you|"
    r"nope|"
    r"cancel|"
    r"cancel this|"
    r"cancel(?: the| my)? order|"
    r"cancel confirmation|"
    r"don't order|"
    r"do not order|"
    r"don't place(?: the| my| it)?(?: order)?|"
    r"do not place(?: the| my| it)?(?: order)?|"
    r"never mind|"
    r"nevermind|"
    r"stop|"
    r"abort|"
    r"reject|"
    r"skip(?: it| this)?"
    r")$"
)

# Hedging, modification, or question tokens that MUST disqualify affirmative consent.
_AMBIGUITY_OR_MOD_RE = re.compile(
    r"\b(?:maybe|looks good|sounds good|not sure|wait|hold on|what else|"
    r"change|modify|remove|add|instead|later|but|however|actually|if|unless|might|possibly)\b"
)

# MCP tool errors proving the backend rolled back / rejected BEFORE creating an order.
# NOTE: `PREVIEW_ALREADY_USED`, `INTERNAL_TOOL_ERROR`, and `MCP_PROTOCOL_ERROR` are
# intentionally EXCLUDED because they must trigger reconciliation instead of release.
PROVEN_NON_PLACEMENT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "PREVIEW_NOT_FOUND",
        "PREVIEW_EXPIRED",
        "PRICE_DRIFT",
        "HIGH_VALUE_CONFIRMATION_REQUIRED",
        "ORDER_RESTAURANT_UNAVAILABLE",
        "ORDER_DISH_UNAVAILABLE",
        "RESTAURANT_CLOSED",
        "RESTAURANT_INACTIVE",
        "EMPTY_CART",
        "DIET_VIOLATION",
        "ALLERGEN_VIOLATION",
        "INVALID_ARGUMENT",
        "ORDER_CONFLICT",
        "AUTHENTICATION_FAILED",
    }
)


def _normalize_utterance(text: str) -> str:
    """Normalize punctuation and whitespace while preserving apostrophes and `?`."""
    cleaned = (text or "").strip().lower()
    # Collapse internal whitespace and replace commas/semicolons/periods/exclamations.
    cleaned = cleaned.replace("\u2019", "'")
    cleaned = re.sub(r"[,;!.]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def classify_confirmation_utterance(raw_user_message: str) -> ConfirmationDecision:
    """Deterministically verify whether a raw user message is explicit consent, rejection, or ambiguous."""
    raw = (raw_user_message or "").strip()
    if not raw or "?" in raw:
        return "ambiguous"
    # Reject invisible zero-width / BiDi override / control characters (anti-spoofing).
    if any(
        (ord(ch) < 32 and ch not in ("\t", "\n", "\r"))
        or unicodedata.category(ch) == "Cf"
        or (unicodedata.category(ch) == "Cc" and ch not in ("\t", "\n", "\r"))
        for ch in raw
    ):
        return "ambiguous"

    norm = _normalize_utterance(raw)
    if not norm:
        return "ambiguous"

    if _NEGATIVE_RE.match(norm):
        return "negative"

    if _AMBIGUITY_OR_MOD_RE.search(norm):
        return "ambiguous"

    if _AFFIRMATIVE_RE.match(norm):
        return "affirmative"

    return "ambiguous"


def verify_preview_binding(
    *,
    pending_confirmation: Mapping[str, Any] | None,
    checkout_preview: Mapping[str, Any] | None,
    vault_preview_id: str,
    vault_total_amount: Decimal,
    has_high_value_secret: bool,
) -> str | None:
    """Verify exact consistency between user-facing preview state and the DB vault.

    Returns `None` when binding is valid, or a safe human-readable error message
    if any field mismatches or is missing (fail closed).
    """
    if not pending_confirmation:
        return (
            "There is no pending checkout preview awaiting confirmation in this conversation. "
            "Please request a checkout preview first."
        )
    if pending_confirmation.get("kind") not in ("normal_order", "high_value_order"):
        return "There is no pending order confirmation to approve."

    state_preview_id = str(pending_confirmation.get("preview_id") or "").strip()
    if not state_preview_id or state_preview_id != vault_preview_id:
        return (
            "The pending confirmation does not match the active checkout preview. "
            "Please request a fresh checkout preview before confirming."
        )

    if not checkout_preview:
        return (
            "The displayed checkout preview details are missing. "
            "Please generate a fresh checkout preview before confirming."
        )

    public_preview_id = str(checkout_preview.get("preview_id") or "").strip()
    if public_preview_id != vault_preview_id:
        return (
            "The displayed checkout preview does not match the active preview record. "
            "Please request a fresh checkout preview before confirming."
        )

    try:
        shown_total = quantize_money(Decimal(str(checkout_preview.get("total_amount"))))
        pending_total = quantize_money(Decimal(str(pending_confirmation.get("total_amount"))))
        vault_total = quantize_money(vault_total_amount)
    except Exception:
        return "The preview total could not be verified. Please request a fresh checkout preview."

    if shown_total != vault_total or pending_total != vault_total:
        return (
            "The checkout preview total does not match the stored preview. "
            "No order was placed. Please request a fresh checkout preview."
        )

    requires_hv = vault_total > HIGH_VALUE_THRESHOLD
    shown_requires_hv = bool(checkout_preview.get("requires_high_value_confirm", False))
    expected_kind = "high_value_order" if requires_hv else "normal_order"

    if shown_requires_hv != requires_hv or pending_confirmation.get("kind") != expected_kind:
        return (
            "The high-value confirmation requirement does not match the stored preview. "
            "No order was placed. Please request a fresh checkout preview."
        )

    if requires_hv and not has_high_value_secret:
        return (
            "The required high-value confirmation token is missing for this preview. "
            "No order was placed. Please request a fresh checkout preview."
        )

    return None


# Explicit affirmative utterances for cancelling an already-placed order.
_CANCEL_AFFIRMATIVE_RE = re.compile(
    r"^(?:"
    r"yes|"
    r"yes please|"
    r"yes cancel|"
    r"yes cancel it|"
    r"yes cancel(?: the| my)? order|"
    r"yes go ahead|"
    r"yes go ahead and cancel(?: the| my)? order|"
    r"confirm|"
    r"confirmed|"
    r"confirm cancel|"
    r"confirm cancellation|"
    r"cancel it|"
    r"cancel(?: the| my)? order|"
    r"go ahead|"
    r"go ahead and cancel(?: it| the order| my order)?|"
    r"proceed with cancellation"
    r")(?:\s+please)?$"
)

# Explicit negative utterances aborting cancellation (keeps the placed order).
_CANCEL_NEGATIVE_RE = re.compile(
    r"^(?:"
    r"no|"
    r"no thanks|"
    r"no thank you|"
    r"nope|"
    r"(?:no )?keep it|"
    r"(?:no )?keep(?: the| my)? order|"
    r"(?:no )?don't cancel|"
    r"(?:no )?do not cancel|"
    r"(?:no )?don't cancel(?: the| my| it)?(?: order)?|"
    r"(?:no )?do not cancel(?: the| my| it)?(?: order)?|"
    r"never mind|"
    r"nevermind|"
    r"stop|"
    r"abort|"
    r"abort cancellation"
    r")$"
)


def classify_cancel_confirmation_utterance(raw_user_message: str) -> ConfirmationDecision:
    """Deterministically verify explicit confirmation/rejection to cancel a placed order."""
    raw = (raw_user_message or "").strip()
    if not raw or "?" in raw:
        return "ambiguous"
    if any(
        (ord(ch) < 32 and ch not in ("\t", "\n", "\r"))
        or unicodedata.category(ch) == "Cf"
        or (unicodedata.category(ch) == "Cc" and ch not in ("\t", "\n", "\r"))
        for ch in raw
    ):
        return "ambiguous"

    norm = _normalize_utterance(raw)
    if not norm:
        return "ambiguous"
    if _CANCEL_NEGATIVE_RE.match(norm):
        return "negative"
    if _AMBIGUITY_OR_MOD_RE.search(norm):
        return "ambiguous"
    if _CANCEL_AFFIRMATIVE_RE.match(norm):
        return "affirmative"
    return "ambiguous"


def _strip_forbidden_keys(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): _strip_forbidden_keys(v)
            for k, v in value.items()
            if str(k).lower() not in FORBIDDEN_STATE_KEYS
        }
    if isinstance(value, list):
        return [_strip_forbidden_keys(item) for item in value]
    return value


def sanitize_order_payload(order: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize untrusted catalog labels and strip secret keys before checkpoint persistence."""
    cleaned: dict[str, Any] = _strip_forbidden_keys(dict(order))
    if isinstance(cleaned.get("restaurant_name"), str):
        cleaned["restaurant_name"] = sanitize_catalog_label(
            cleaned["restaurant_name"],
            fallback="[Restaurant name omitted for safety]",
        )
    if isinstance(cleaned.get("items"), list):
        safe_items: list[Any] = []
        for entry in cleaned["items"]:
            if isinstance(entry, Mapping):
                item_copy = dict(entry)
                if isinstance(item_copy.get("dish_name"), str):
                    item_copy["dish_name"] = sanitize_catalog_label(item_copy["dish_name"])
                safe_items.append(item_copy)
            else:
                safe_items.append(entry)
        cleaned["items"] = safe_items
    return cleaned


def format_order_tracking(tracking: Mapping[str, Any]) -> str:
    """Format a strictly grounded tracking status response from MCP `track_order`."""
    order_id = str(tracking.get("order_id") or tracking.get("id") or "")
    status = str(tracking.get("status") or "unknown")
    lines = [f"Order status for {order_id}: {status}."]
    if tracking.get("eta_minutes") is not None:
        lines.append(f"Estimated ETA: {tracking['eta_minutes']} min.")
    if tracking.get("can_cancel") is True:
        lines.append("This order can still be cancelled if you ask me to cancel it.")
    elif status == "cancelled":
        lines.append("This order has been cancelled.")
    else:
        lines.append("This order can no longer be cancelled.")
    timeline = tracking.get("timeline")
    if isinstance(timeline, list) and timeline:
        lines.append("Timeline:")
        for step in timeline:
            if isinstance(step, Mapping):
                label = neutralize_untrusted_text(str(step.get("status", "")))
                ts = step.get("timestamp")
                lines.append(f"- {label}: {ts if ts else 'pending'}")
    return "\n".join(lines)


def format_order_cancelled(order: Mapping[str, Any]) -> str:
    """Format a grounded confirmation message after MCP `cancel_order` succeeds."""
    safe = sanitize_order_payload(order)
    order_id = str(safe.get("id") or safe.get("order_id") or "")
    status = str(safe.get("status") or "cancelled")
    rest_name = str(safe.get("restaurant_name") or safe.get("restaurant_id") or "")
    lines = [
        f"Order {order_id} ({rest_name}) status: {status}."
        if rest_name
        else f"Order {order_id} status: {status}."
    ]
    if safe.get("cancelled_at"):
        lines.append(f"Cancelled at: {safe['cancelled_at']}")
    if safe.get("cancellation_reason"):
        lines.append(
            f"Reason: {neutralize_untrusted_text(str(safe['cancellation_reason']))}"
        )
    return "\n".join(lines)


def format_order_confirmation(
    order: Mapping[str, Any],
    *,
    reconciled: bool = False,
) -> str:
    """Format a strictly grounded order confirmation message from verified backend output."""
    rest_name = sanitize_catalog_label(
        str(order.get("restaurant_name") or order.get("restaurant_id") or ""),
        fallback="[Restaurant name omitted for safety]",
    )
    order_id = str(order.get("id") or "")
    status = str(order.get("status") or "")
    header = (
        f"Your order has been reconciled and is confirmed — {rest_name}:"
        if reconciled
        else f"Order placed — {rest_name}:"
    )
    lines = [
        header,
        f"Order ID: {order_id}",
        f"Status: {status}",
    ]
    for item in order.get("items") or []:
        name = sanitize_catalog_label(str(item.get("dish_name", "")))
        lines.append(
            f"- {name} ({item.get('dish_id')}) × {item.get('quantity')} — "
            f"₹{float(item.get('unit_price', 0)):.2f} each = ₹{float(item.get('line_total', 0)):.2f}"
        )
    lines.append(f"Subtotal: ₹{float(order.get('subtotal', 0)):.2f}")
    lines.append(f"Delivery fee: ₹{float(order.get('delivery_fee', 0)):.2f}")
    lines.append(f"Tax: ₹{float(order.get('tax_amount', 0)):.2f}")
    lines.append(f"Total: ₹{float(order.get('total_amount', 0)):.2f} {order.get('currency', 'INR')}")
    if order.get("eta_minutes") is not None:
        lines.append(f"Estimated delivery ETA: {order['eta_minutes']} min.")
    if order.get("delivery_address"):
        lines.append(
            f"Delivery address: {neutralize_untrusted_text(str(order['delivery_address']))}"
        )
    if order.get("high_value_confirmed") is True:
        lines.append("High-value confirmation recorded.")
    return "\n".join(lines)
