"""Authenticated asynchronous MCP client wrapper for Twiggy Genie (`mcp==2.4.1`).

Design & security guarantees:
- Connects to the configured remote Streamable HTTP endpoint (`/mcp`) using the
  official Python MCP SDK (`streamable_http_client` + `ClientSession`) and
  `httpx2.AsyncClient` (required by `mcp==2.4.1`).
- Requires a per-invocation/per-session user bearer token (wrapped in `SecretStr`,
  never logged, never cached globally, never shared across users).
- Enforces an explicit 8-tool allowlist and rejects `user_id` / `user_confirmed`
  and unknown arguments before network dispatch.
- Strips `confirmation_token` and `high_value_confirmation_token` from
  `preview_order` on ALL ordinary tool results (`invoke_tool`). Callers needing
  checkout secrets must explicitly use `invoke_preview_order()`, which separates
  sanitized preview data from `PreviewSecrets` (with `repr=False` token fields).
- Bounded timeouts with at most ONE retry on transient read failures and ZERO
  automatic retries on write tools (surfacing `AMBIGUOUS_WRITE_FAILURE` when a
  transport failure leaves write outcome unknown).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import StreamableHTTPError, streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr

from app.agent.config import get_agent_config
from app.core.exceptions import DomainError
from app.core.logging_security import install_secret_log_protection
from app.core.observability import (
    REQUEST_ID_HEADER,
    get_metrics_registry,
    get_request_id,
)
from app.core.utils import quantize_money

logger = logging.getLogger(__name__)
install_secret_log_protection()

READ_TOOLS: frozenset[str] = frozenset(
    {"search_restaurants", "get_menu", "view_cart", "track_order"}
)
WRITE_TOOLS: frozenset[str] = frozenset(
    {"add_to_cart", "preview_order", "place_order", "cancel_order"}
)
ALLOWED_TOOLS: frozenset[str] = READ_TOOLS | WRITE_TOOLS

FORBIDDEN_TOOL_ARGS: frozenset[str] = frozenset({"user_id", "user_confirmed"})
PREVIEW_SECRET_FIELDS: tuple[str, ...] = (
    "confirmation_token",
    "high_value_confirmation_token",
)

# Exact parameter allowlists matching the 8 registered Phase 5.2–5.3 MCP tools.
TOOL_ALLOWED_ARGS: dict[str, frozenset[str]] = {
    "search_restaurants": frozenset(
        {
            "city",
            "cuisine",
            "is_open",
            "min_rating",
            "price_band",
            "q",
            "sort_by",
            "sort_order",
            "limit",
            "offset",
        }
    ),
    "get_menu": frozenset(
        {
            "restaurant_id",
            "veg_type",
            "jain_friendly",
            "min_spice",
            "max_spice",
            "exclude_allergen",
            "min_price",
            "max_price",
            "q",
            "sort_by",
            "sort_order",
            "limit",
            "offset",
        }
    ),
    "view_cart": frozenset(),
    "track_order": frozenset({"order_id"}),
    "add_to_cart": frozenset({"dish_id", "quantity", "expected_version"}),
    "preview_order": frozenset({"delivery_address"}),
    "place_order": frozenset(
        {"preview_id", "confirmation_token", "high_value_confirmation_token"}
    ),
    "cancel_order": frozenset({"order_id", "reason"}),
}

_ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_TRANSIENT_HTTPX_ERRORS = (
    httpx2.ConnectError,
    httpx2.ConnectTimeout,
    httpx2.PoolTimeout,
    httpx2.ReadTimeout,
    httpx2.WriteTimeout,
    httpx2.RemoteProtocolError,
    httpx2.ReadError,
    httpx2.WriteError,
)


# ---------------------------------------------------------------------------
# Typed MCP client exceptions (framework-independent `DomainError` hierarchy)
# ---------------------------------------------------------------------------


class MCPClientError(DomainError):
    """Base exception for normalized MCP client errors."""

    default_code = "MCP_CLIENT_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        tool_name: str | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
        self.tool_name = tool_name


class MCPAuthenticationError(MCPClientError, PermissionError):
    """Raised when the bearer token is missing, malformed, rejected, or expired."""

    default_code = "AUTHENTICATION_FAILED"


class MCPDiscoveryError(MCPClientError):
    """Raised when tool discovery returns an incomplete, unexpected, or invalid tool set."""

    default_code = "MCP_DISCOVERY_ERROR"


class MCPConnectionError(MCPClientError):
    """Raised on network, transport, or timeout errors talking to `/mcp`."""

    default_code = "MCP_CONNECTION_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        tool_name: str | None = None,
        ambiguous_write: bool = False,
    ) -> None:
        super().__init__(
            message,
            code=code,
            details=details,
            tool_name=tool_name,
        )
        self.ambiguous_write = ambiguous_write


class MCPToolError(MCPClientError):
    """Normalized server-side tool execution error preserving domain error codes."""

    default_code = "MCP_TOOL_ERROR"


# ---------------------------------------------------------------------------
# Structured result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiscoveredTool:
    """Safe, sanitized metadata describing one discovered MCP tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    read_only_hint: bool | None
    destructive_hint: bool | None
    idempotent_hint: bool | None


@dataclass(frozen=True, slots=True)
class ToolDiscoveryResult:
    """Validated discovery result confirming all eight expected commerce tools."""

    tools: dict[str, DiscoveredTool]
    tool_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MCPToolTraceEvent:
    """Secret-free telemetry event emitted per MCP tool call attempt."""

    tool_name: str
    attempt: int
    duration_ms: float
    is_write: bool
    ok: bool
    error_code: str | None = None
    ambiguous_write: bool = False
    retried: bool = False
    will_retry: bool = False


MCPTraceCallback = Callable[[MCPToolTraceEvent], None]


@dataclass(frozen=True, slots=True)
class PreviewSecrets:
    """Checkout confirmation tokens kept strictly separate from LLM-facing state.

    Both token fields use `repr=False` to prevent accidental logging or dumps.
    """

    preview_id: str
    confirmation_token: str = field(repr=False)
    high_value_confirmation_token: str | None = field(default=None, repr=False)
    total_amount: Decimal = Decimal("0.00")
    expires_at: str | None = None


@dataclass(frozen=True, slots=True)
class SanitizedPreviewResult:
    """Explicitly separated `preview_order` output for trusted backend callers."""

    public_preview: dict[str, Any]
    secrets: PreviewSecrets


# ---------------------------------------------------------------------------
# Normalization & sanitization helpers
# ---------------------------------------------------------------------------


def _extract_first_error_text(result: Any) -> str:
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text.strip():
            return text.strip()
    return ""


def parse_mcp_tool_error(tool_name: str, raw_text: str) -> MCPToolError:
    """Normalize an MCP `CallToolResult(is_error=True)` message into `MCPToolError`.

    Safely extracts the JSON `{code, message, details}` envelope after the SDK's
    `Error executing tool <tool_name>: ` prefix. Never exposes tracebacks, SQL,
    credentials, or internal hostnames when the envelope is malformed or generic.
    """
    cleaned = (raw_text or "").strip()
    prefix = f"Error executing tool {tool_name}: "
    candidate = cleaned[len(prefix) :] if cleaned.startswith(prefix) else cleaned

    if candidate.startswith("{"):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            code = parsed.get("code")
            message = parsed.get("message")
            details = parsed.get("details")
            if isinstance(code, str) and _ERROR_CODE_RE.match(code):
                safe_message = (
                    message.strip()
                    if isinstance(message, str) and message.strip()
                    else f"Tool '{tool_name}' failed with code {code}."
                )
                safe_details = details if isinstance(details, dict) else {}
                return MCPToolError(
                    safe_message,
                    code=code,
                    details=safe_details,
                    tool_name=tool_name,
                )

    # Detect Pydantic schema validation errors emitted by FastMCP/MCPServer.
    if "validation error" in candidate.lower():
        return MCPToolError(
            f"Invalid arguments provided to tool '{tool_name}'.",
            code="INVALID_ARGUMENT",
            details={},
            tool_name=tool_name,
        )

    return MCPToolError(
        f"Tool '{tool_name}' failed unexpectedly.",
        code="INTERNAL_TOOL_ERROR",
        details={},
        tool_name=tool_name,
    )


def _strip_preview_secrets(payload: Mapping[str, Any]) -> SanitizedPreviewResult:
    """Separate sensitive checkout tokens from LLM-safe preview fields."""
    public_preview = {
        k: v for k, v in payload.items() if k not in PREVIEW_SECRET_FIELDS
    }
    preview_id = payload.get("preview_id")
    confirm_tok = payload.get("confirmation_token")
    hv_tok = payload.get("high_value_confirmation_token")
    total_raw = payload.get("total_amount")
    expires_raw = payload.get("expires_at")

    if not isinstance(preview_id, str) or not preview_id.strip():
        raise MCPToolError(
            "Preview response missing valid preview_id.",
            code="MALFORMED_RESPONSE",
            tool_name="preview_order",
        )
    if not isinstance(confirm_tok, str) or not confirm_tok.strip():
        raise MCPToolError(
            "Preview response missing confirmation_token.",
            code="MALFORMED_RESPONSE",
            tool_name="preview_order",
        )
    if hv_tok is not None and not isinstance(hv_tok, str):
        raise MCPToolError(
            "Preview response contains invalid high_value_confirmation_token.",
            code="MALFORMED_RESPONSE",
            tool_name="preview_order",
        )
    try:
        total_dec = quantize_money(Decimal(str(total_raw)))
    except Exception as exc:
        raise MCPToolError(
            "Preview response contains invalid total_amount.",
            code="MALFORMED_RESPONSE",
            tool_name="preview_order",
        ) from exc

    secrets = PreviewSecrets(
        preview_id=preview_id,
        confirmation_token=confirm_tok,
        high_value_confirmation_token=hv_tok,
        total_amount=total_dec,
        expires_at=str(expires_raw) if expires_raw is not None else None,
    )
    return SanitizedPreviewResult(public_preview=public_preview, secrets=secrets)


def _parse_success_payload(tool_name: str, result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return dict(structured)

    raw_text = _extract_first_error_text(result)
    if not raw_text:
        raise MCPToolError(
            f"Tool '{tool_name}' returned an empty response.",
            code="MALFORMED_RESPONSE",
            tool_name=tool_name,
        )
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MCPToolError(
            f"Tool '{tool_name}' returned non-JSON content.",
            code="MALFORMED_RESPONSE",
            tool_name=tool_name,
        ) from exc
    if not isinstance(parsed, dict):
        raise MCPToolError(
            f"Tool '{tool_name}' returned an unexpected payload shape.",
            code="MALFORMED_RESPONSE",
            tool_name=tool_name,
        )
    return parsed


def _unwrap_exception(exc: BaseException) -> BaseException:
    """Unwrap nested `BaseExceptionGroup` raised by AnyIO task groups."""
    current = exc
    while isinstance(current, BaseExceptionGroup) and current.exceptions:
        current = current.exceptions[0]
    return current


def _classify_transport_exception(
    exc: BaseException,
    *,
    tool_name: str | None = None,
    is_write: bool = False,
) -> MCPClientError:
    inner = _unwrap_exception(exc)

    if isinstance(inner, MCPClientError):
        return inner

    if isinstance(inner, httpx2.HTTPStatusError):
        status_code = inner.response.status_code
        if status_code in (401, 403):
            return MCPAuthenticationError(
                "Invalid or expired authentication token.",
                code="AUTHENTICATION_FAILED",
                details={"status_code": status_code},
                tool_name=tool_name,
            )
        if status_code == 404:
            return MCPConnectionError(
                "MCP session or endpoint not found.",
                code="MCP_ENDPOINT_NOT_FOUND",
                details={"status_code": status_code},
                tool_name=tool_name,
                ambiguous_write=is_write,
            )
        return MCPConnectionError(
            "MCP server rejected the request.",
            code="AMBIGUOUS_WRITE_FAILURE" if is_write else "MCP_CONNECTION_ERROR",
            details={"status_code": status_code},
            tool_name=tool_name,
            ambiguous_write=is_write,
        )

    if isinstance(inner, MCPError):
        return MCPToolError(
            f"MCP protocol error while executing '{tool_name or 'session'}'.",
            code="MCP_PROTOCOL_ERROR",
            details={"rpc_code": getattr(inner, "code", None)},
            tool_name=tool_name,
        )

    if isinstance(inner, (TimeoutError, *_TRANSIENT_HTTPX_ERRORS, StreamableHTTPError)):
        if is_write:
            return MCPConnectionError(
                f"Write tool '{tool_name}' encountered a transport failure; outcome is unknown. Do not retry automatically.",
                code="AMBIGUOUS_WRITE_FAILURE",
                details={},
                tool_name=tool_name,
                ambiguous_write=True,
            )
        return MCPConnectionError(
            "Unable to reach the MCP server within the allowed timeout.",
            code="MCP_CONNECTION_ERROR",
            details={},
            tool_name=tool_name,
            ambiguous_write=False,
        )

    return MCPConnectionError(
        "Unexpected MCP client communication error.",
        code="AMBIGUOUS_WRITE_FAILURE" if is_write else "MCP_CONNECTION_ERROR",
        details={},
        tool_name=tool_name,
        ambiguous_write=is_write,
    )


def _validate_tool_call_inputs(
    tool_name: str,
    arguments: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if tool_name not in ALLOWED_TOOLS:
        raise MCPToolError(
            f"Tool '{tool_name}' is not in the allowed commerce tool set.",
            code="UNKNOWN_TOOL",
            tool_name=tool_name,
        )
    if arguments is None:
        return {}
    if not isinstance(arguments, Mapping):
        raise MCPToolError(
            f"Arguments for tool '{tool_name}' must be a mapping.",
            code="INVALID_ARGUMENT",
            tool_name=tool_name,
        )

    clean_args = dict(arguments)
    forbidden = sorted(FORBIDDEN_TOOL_ARGS & set(clean_args.keys()))
    if forbidden:
        raise MCPToolError(
            f"Forbidden argument(s) not permitted: {', '.join(forbidden)}.",
            code="INVALID_ARGUMENT",
            details={"forbidden_args": forbidden},
            tool_name=tool_name,
        )

    allowed_keys = TOOL_ALLOWED_ARGS[tool_name]
    unknown = sorted(set(clean_args.keys()) - allowed_keys)
    if unknown:
        raise MCPToolError(
            f"Unsupported argument(s) for tool '{tool_name}': {', '.join(unknown)}.",
            code="INVALID_ARGUMENT",
            details={"unknown_args": unknown},
            tool_name=tool_name,
        )
    return clean_args


# ---------------------------------------------------------------------------
# Per-session authenticated MCP client wrapper
# ---------------------------------------------------------------------------


class AuthenticatedMCPClient:
    """Short-lived, single-user authenticated Streamable HTTP MCP client.

    Instantiate once per graph execution turn using the caller's verified bearer
    token, enter via `async with`, invoke tools, and exit to terminate the MCP
    session and close `httpx2.AsyncClient` reliably.
    """

    def __init__(
        self,
        *,
        bearer_token: str | SecretStr,
        mcp_server_url: str | None = None,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float | None = None,
        write_timeout_seconds: float = 10.0,
        pool_timeout_seconds: float = 5.0,
        transport: httpx2.AsyncBaseTransport | None = None,
        trace_callback: MCPTraceCallback | None = None,
    ) -> None:
        raw_tok = (
            bearer_token.get_secret_value()
            if isinstance(bearer_token, SecretStr)
            else bearer_token
        )
        if not isinstance(raw_tok, str) or not raw_tok.strip():
            raise MCPAuthenticationError("Missing or empty bearer token.")
        if " " in raw_tok.strip():
            raise MCPAuthenticationError("Malformed bearer token.")

        cfg = get_agent_config()
        install_secret_log_protection()
        self._bearer_token: SecretStr | None = SecretStr(raw_tok.strip())
        self.mcp_server_url = (
            mcp_server_url.strip() if mcp_server_url is not None else cfg.mcp_server_url
        )
        self.read_timeout_seconds = (
            read_timeout_seconds
            if read_timeout_seconds is not None
            else min(cfg.llm_timeout_seconds, 15.0)
        )
        self._timeout = httpx2.Timeout(
            connect=connect_timeout_seconds,
            read=self.read_timeout_seconds,
            write=write_timeout_seconds,
            pool=pool_timeout_seconds,
        )
        self._transport = transport
        self._trace_callback = trace_callback
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._discovery_cache: ToolDiscoveryResult | None = None
        self._last_auth_status: int | None = None

    def __repr__(self) -> str:
        return f"AuthenticatedMCPClient(url={self.mcp_server_url!r}, connected={self._session is not None})"

    async def __aenter__(self) -> AuthenticatedMCPClient:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open `httpx2.AsyncClient`, connect Streamable HTTP, and initialize `ClientSession`."""
        if self._session is not None:
            return
        if self._bearer_token is None:
            raise MCPAuthenticationError("Client bearer token has already been released.")

        async def _record_auth_status(response: httpx2.Response) -> None:
            if response.status_code in (401, 403):
                self._last_auth_status = response.status_code

        stack = AsyncExitStack()
        try:
            outbound_headers = {
                "Authorization": f"Bearer {self._bearer_token.get_secret_value()}"
            }
            req_id = get_request_id()
            if req_id is not None:
                outbound_headers[REQUEST_ID_HEADER] = req_id
            http_client = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=outbound_headers,
                    timeout=self._timeout,
                    transport=self._transport,
                    event_hooks={"response": [_record_auth_status]},
                )
            )
            read_stream, write_stream = await stack.enter_async_context(
                streamable_http_client(
                    self.mcp_server_url,
                    http_client=http_client,
                    terminate_on_close=True,
                )
            )
            session = await stack.enter_async_context(
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=self.read_timeout_seconds,
                )
            )
            await session.initialize()
        except BaseException as exc:
            await stack.aclose()
            auth_status = self._last_auth_status
            self._last_auth_status = None
            if auth_status in (401, 403):
                raise MCPAuthenticationError(
                    "Invalid or expired authentication token.",
                    code="AUTHENTICATION_FAILED",
                    details={"status_code": auth_status},
                ) from None
            raise _classify_transport_exception(exc) from None

        self._stack = stack
        self._session = session

    async def close(self) -> None:
        """Terminate the MCP session, close HTTP client, and release bearer token reference."""
        stack = self._stack
        self._stack = None
        self._session = None
        self._discovery_cache = None
        self._bearer_token = None
        self._last_auth_status = None
        if stack is not None:
            await stack.aclose()

    def _require_session(self) -> ClientSession:
        if self._session is None:
            raise MCPConnectionError(
                "MCP client session is not connected; use `async with AuthenticatedMCPClient(...)`."
            )
        return self._session

    async def discover_tools(
        self,
        *,
        force_refresh: bool = False,
    ) -> ToolDiscoveryResult:
        """Discover and validate the exact expected 8-tool set on this session."""
        if self._discovery_cache is not None and not force_refresh:
            return self._discovery_cache

        session = self._require_session()
        try:
            listed = await session.list_tools()
        except BaseException as exc:
            auth_status = self._last_auth_status
            self._last_auth_status = None
            if auth_status in (401, 403):
                raise MCPAuthenticationError(
                    "Invalid or expired authentication token.",
                    code="AUTHENTICATION_FAILED",
                    details={"status_code": auth_status},
                ) from None
            raise _classify_transport_exception(exc) from None

        raw_tools = getattr(listed, "tools", None)
        if not isinstance(raw_tools, list):
            raise MCPDiscoveryError("MCP list_tools returned malformed response.")

        discovered: dict[str, DiscoveredTool] = {}
        for tool in raw_tools:
            name = getattr(tool, "name", None)
            if not isinstance(name, str) or not name:
                raise MCPDiscoveryError("Discovered tool missing valid name.")
            if name in discovered:
                raise MCPDiscoveryError(f"Duplicate tool discovered: {name!r}.")
            schema = getattr(tool, "input_schema", None)
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise MCPDiscoveryError(
                    f"Discovered tool {name!r} has an invalid input schema."
                )
            annotations = getattr(tool, "annotations", None)
            discovered[name] = DiscoveredTool(
                name=name,
                description=getattr(tool, "description", None) or "",
                input_schema=dict(schema),
                output_schema=(
                    dict(tool.output_schema)
                    if isinstance(getattr(tool, "output_schema", None), dict)
                    else None
                ),
                read_only_hint=getattr(annotations, "read_only_hint", None),
                destructive_hint=getattr(annotations, "destructive_hint", None),
                idempotent_hint=getattr(annotations, "idempotent_hint", None),
            )

        found_names = set(discovered.keys())
        missing = sorted(ALLOWED_TOOLS - found_names)
        unexpected = sorted(found_names - ALLOWED_TOOLS)
        if missing or unexpected:
            raise MCPDiscoveryError(
                "Discovered MCP tool set does not match the expected Twiggy Genie contract.",
                details={"missing": missing, "unexpected": unexpected},
            )

        result = ToolDiscoveryResult(
            tools=discovered,
            tool_names=tuple(sorted(found_names)),
        )
        self._discovery_cache = result
        return result

    def _emit_trace(self, event: MCPToolTraceEvent) -> None:
        outcome = "ok" if event.ok else ("auth_error" if event.error_code == "AUTHENTICATION_FAILED" else "error")
        get_metrics_registry().record_mcp_tool_call(
            side="client",
            tool_name=event.tool_name,
            outcome=outcome,
            duration_seconds=event.duration_ms / 1000.0,
            retried=event.retried,
        )
        if self._trace_callback is None:
            return
        try:
            self._trace_callback(event)
        except Exception:
            logger.debug("Ignoring MCP trace callback failure.")

    async def _call_raw(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        is_write = tool_name in WRITE_TOOLS
        max_attempts = 1 if is_write else 2
        session = self._require_session()

        for attempt in range(1, max_attempts + 1):
            t0 = time.perf_counter()
            try:
                result = await session.call_tool(
                    tool_name,
                    arguments=arguments,
                    read_timeout_seconds=self.read_timeout_seconds,
                )
            except BaseException as exc:
                duration_ms = (time.perf_counter() - t0) * 1000.0
                auth_status = self._last_auth_status
                self._last_auth_status = None
                if auth_status in (401, 403):
                    self._emit_trace(
                        MCPToolTraceEvent(
                            tool_name=tool_name,
                            attempt=attempt,
                            duration_ms=duration_ms,
                            is_write=is_write,
                            ok=False,
                            error_code="AUTHENTICATION_FAILED",
                            ambiguous_write=False,
                            retried=(attempt > 1),
                            will_retry=False,
                        )
                    )
                    raise MCPAuthenticationError(
                        "Invalid or expired authentication token.",
                        code="AUTHENTICATION_FAILED",
                        details={"status_code": auth_status},
                        tool_name=tool_name,
                    ) from None
                classified = _classify_transport_exception(
                    exc,
                    tool_name=tool_name,
                    is_write=is_write,
                )
                # Retry ONLY transient read failures (never auth failures, never writes).
                will_retry = (
                    not is_write
                    and attempt < max_attempts
                    and isinstance(classified, MCPConnectionError)
                )
                self._emit_trace(
                    MCPToolTraceEvent(
                        tool_name=tool_name,
                        attempt=attempt,
                        duration_ms=duration_ms,
                        is_write=is_write,
                        ok=False,
                        error_code=classified.code,
                        ambiguous_write=bool(
                            isinstance(classified, MCPConnectionError)
                            and classified.ambiguous_write
                        ),
                        retried=(attempt > 1),
                        will_retry=will_retry,
                    )
                )
                if will_retry:
                    logger.warning(
                        "Retrying transient MCP read tool '%s' (attempt %d/%d).",
                        tool_name,
                        attempt + 1,
                        max_attempts,
                    )
                    continue
                raise classified from None

            duration_ms = (time.perf_counter() - t0) * 1000.0
            if getattr(result, "is_error", False):
                parsed_err = parse_mcp_tool_error(
                    tool_name, _extract_first_error_text(result)
                )
                self._emit_trace(
                    MCPToolTraceEvent(
                        tool_name=tool_name,
                        attempt=attempt,
                        duration_ms=duration_ms,
                        is_write=is_write,
                        ok=False,
                        error_code=parsed_err.code,
                        ambiguous_write=False,
                        retried=(attempt > 1),
                        will_retry=False,
                    )
                )
                raise parsed_err
            try:
                payload = _parse_success_payload(tool_name, result)
            except MCPToolError as parsed_err:
                self._emit_trace(
                    MCPToolTraceEvent(
                        tool_name=tool_name,
                        attempt=attempt,
                        duration_ms=duration_ms,
                        is_write=is_write,
                        ok=False,
                        error_code=parsed_err.code,
                        ambiguous_write=False,
                        retried=(attempt > 1),
                        will_retry=False,
                    )
                )
                raise
            self._emit_trace(
                MCPToolTraceEvent(
                    tool_name=tool_name,
                    attempt=attempt,
                    duration_ms=duration_ms,
                    is_write=is_write,
                    ok=True,
                    error_code=None,
                    ambiguous_write=False,
                    retried=(attempt > 1),
                    will_retry=False,
                )
            )
            return payload

        raise MCPConnectionError(
            "Unable to reach the MCP server.",
            tool_name=tool_name,
            ambiguous_write=is_write,
        )

    async def invoke_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoke an allowed MCP tool and return safe, LLM-facing JSON data.

        For `preview_order`, `confirmation_token` and
        `high_value_confirmation_token` are ALWAYS stripped so they can never
        leak into LLM prompts, `AgentState`, or checkpoints. Use
        `invoke_preview_order()` when trusted backend code needs `PreviewSecrets`.
        """
        clean_args = _validate_tool_call_inputs(tool_name, arguments)
        payload = await self._call_raw(tool_name, clean_args)
        if tool_name == "preview_order":
            return _strip_preview_secrets(payload).public_preview
        return payload

    async def invoke_preview_order(
        self,
        *,
        delivery_address: str | None = None,
    ) -> SanitizedPreviewResult:
        """Invoke `preview_order` and explicitly separate public preview data from secret tokens."""
        args: dict[str, Any] = {}
        if delivery_address is not None:
            args["delivery_address"] = delivery_address
        clean_args = _validate_tool_call_inputs("preview_order", args)
        payload = await self._call_raw("preview_order", clean_args)
        return _strip_preview_secrets(payload)

    async def invoke_place_order(
        self,
        *,
        preview_id: str,
        confirmation_token: str,
        high_value_confirmation_token: str | None = None,
    ) -> dict[str, Any]:
        """Invoke `place_order` exactly once (never retries ambiguous transport failures)."""
        args: dict[str, Any] = {
            "preview_id": preview_id,
            "confirmation_token": confirmation_token,
        }
        if high_value_confirmation_token is not None:
            args["high_value_confirmation_token"] = high_value_confirmation_token
        clean_args = _validate_tool_call_inputs("place_order", args)
        return await self._call_raw("place_order", clean_args)
