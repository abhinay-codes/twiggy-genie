"""Central framework-independent domain exception base class.

Design rules:
- Zero FastAPI or Starlette imports.
- Every domain exception carries a stable uppercase `code` (`^[A-Z][A-Z0-9_]*$`),
  a human-readable `message`, and optional JSON-serializable `details`.
- Never put plaintext tokens, passwords, hashes, or secrets into `message` or `details`.
- Existing service exception classes inherit from `DomainError` alongside their
  original stdlib base class (`LookupError`, `ValueError`, `PermissionError`) to
  preserve 100% backwards compatibility with existing callers and REST routers.
"""

from __future__ import annotations

import re
from typing import Any

_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")


class DomainError(Exception):
    """Base exception for all Twiggy Genie service-layer domain errors."""

    default_code: str = "DOMAIN_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        resolved_code = self.default_code if code is None else code
        if not isinstance(resolved_code, str) or not _CODE_PATTERN.match(resolved_code):
            raise ValueError(
                f"Invalid domain error code {resolved_code!r}; "
                "must match uppercase identifier pattern ^[A-Z][A-Z0-9_]*$."
            )
        super().__init__(message)
        self.message = message
        self.code = resolved_code
        self.details: dict[str, Any] = dict(details) if details is not None else {}

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable structured representation of this error."""
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }
