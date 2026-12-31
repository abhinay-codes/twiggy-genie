"""Structured logging, request correlation IDs, and lightweight Prometheus metrics.

Zero external dependencies (stdlib only). Designed for Batch 2 Observability:
- Request correlation ID stored in a `ContextVar` (propagated automatically across
  `anyio.to_thread.run_sync` worker threads) with strict inbound validation.
- Configurable JSON or safe text log formatters integrating
  `redact_sensitive_log_text()` on both log messages and exception tracebacks.
- Thread-safe, bounded-cardinality in-process metrics registry emitting valid
  Prometheus exposition text (`0.0.4`) without exposing PII or sensitive IDs.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections.abc import Mapping
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.core.logging_security import (
    SecretRedactionFilter,
    install_secret_log_protection,
    redact_sensitive_log_text,
)

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_UUID_SEGMENT_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_HEX_ID_SEGMENT_RE = re.compile(r"^[0-9a-fA-F]{24,}$")

# Strict allowlist of extra log record attributes permitted in JSON output.
# Never dumps arbitrary `record.__dict__`, SQL bound parameters, or request bodies.
_ALLOWED_EXTRA_FIELDS: frozenset[str] = frozenset(
    {
        "event",
        "http_method",
        "route",
        "status_code",
        "status_class",
        "duration_ms",
        "tool_name",
        "node_name",
        "error_code",
        "attempt",
        "is_write",
    }
)

# Bounded label allowlists for Prometheus metrics (prevents cardinality explosions).
ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
)
ALLOWED_STATUS_CLASSES: frozenset[str] = frozenset(
    {"1xx", "2xx", "3xx", "4xx", "5xx", "other"}
)
ALLOWED_CHAT_OUTCOMES: frozenset[str] = frozenset(
    {"ok", "busy", "timeout", "auth_error", "upstream_error", "invalid_output", "tool_error", "error"}
)
ALLOWED_LLM_STATUSES: frozenset[str] = frozenset(
    {"ok", "timeout", "invalid_output", "provider_error", "not_configured"}
)
ALLOWED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "search_restaurants",
        "get_menu",
        "view_cart",
        "track_order",
        "add_to_cart",
        "preview_order",
        "place_order",
        "cancel_order",
        "other",
    }
)
ALLOWED_MCP_SIDES: frozenset[str] = frozenset({"client", "server"})
ALLOWED_MCP_OUTCOMES: frozenset[str] = frozenset({"ok", "error", "timeout", "auth_error"})
ALLOWED_RATE_LIMIT_OUTCOMES: frozenset[str] = frozenset({"allowed", "limited", "error"})
ALLOWED_SQL_OPS: frozenset[str] = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "OTHER"})
ALLOWED_TIMEOUT_COMPONENTS: frozenset[str] = frozenset({"chat", "llm", "mcp", "db"})
ALLOWED_READINESS_DEPS: frozenset[str] = frozenset({"database", "redis", "other"})
ALLOWED_TOKEN_KINDS: frozenset[str] = frozenset({"input", "output", "total"})
ALLOWED_AGENT_NODES: frozenset[str] = frozenset(
    {
        "validate_context",
        "classify_request",
        "discover_restaurants",
        "discover_menu",
        "dish_info",
        "view_cart",
        "add_to_cart",
        "update_quantity",
        "remove_item",
        "preview_order",
        "confirm_order",
        "reject_confirmation",
        "track_order",
        "cancel_order_request",
        "confirm_cancel_order",
        "other",
    }
)
DEFAULT_LATENCY_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)
MAX_ROUTE_LABELS = 128

_request_id_var: ContextVar[str | None] = ContextVar(
    "twiggy_genie_request_id",
    default=None,
)


# ---------------------------------------------------------------------------
# Request correlation ID helpers
# ---------------------------------------------------------------------------


def validate_request_id(raw_value: str | None) -> str | None:
    """Return `raw_value` stripped if it satisfies strict safe format, else `None`."""
    if not isinstance(raw_value, str):
        return None
    cleaned = raw_value.strip()
    if not cleaned or not _REQUEST_ID_RE.match(cleaned):
        return None
    return cleaned


def generate_request_id() -> str:
    """Generate a new 32-character lowercase hex request ID."""
    return uuid4().hex


def resolve_request_id(raw_value: str | None) -> str:
    """Use a validated inbound request ID or generate a fresh safe ID."""
    return validate_request_id(raw_value) or generate_request_id()


def get_request_id() -> str | None:
    """Return the current request correlation ID, or `None` outside request context."""
    return _request_id_var.get()


def set_request_id(request_id: str) -> Token[str | None]:
    """Bind a validated request correlation ID to the current execution context."""
    return _request_id_var.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    """Restore the previous request correlation ID context using `token`."""
    _request_id_var.reset(token)


# ---------------------------------------------------------------------------
# Structured JSON & safe text log formatters
# ---------------------------------------------------------------------------


def _format_timestamp_utc(created: float) -> str:
    return (
        datetime.fromtimestamp(created, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _format_sanitized_exception(
    formatter: logging.Formatter,
    record: logging.LogRecord,
) -> str | None:
    if record.exc_info:
        raw_exc = formatter.formatException(record.exc_info)
        return redact_sensitive_log_text(raw_exc)
    if record.exc_text:
        return redact_sensitive_log_text(record.exc_text)
    return None


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON log formatter with mandatory secret/PII & traceback redaction."""

    def format(self, record: logging.LogRecord) -> str:
        raw_message = record.getMessage()
        payload: dict[str, Any] = {
            "timestamp": _format_timestamp_utc(record.created),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_log_text(raw_message),
        }
        req_id = getattr(record, "request_id", None) or get_request_id()
        if req_id is not None:
            payload["request_id"] = req_id

        for field_name in _ALLOWED_EXTRA_FIELDS:
            if field_name in record.__dict__:
                val = record.__dict__[field_name]
                if isinstance(val, str):
                    val = redact_sensitive_log_text(val)
                elif not isinstance(val, (int, float, bool)) and val is not None:
                    val = redact_sensitive_log_text(str(val))
                payload[field_name] = val

        safe_exc = _format_sanitized_exception(self, record)
        if safe_exc is not None:
            payload["exc_info"] = safe_exc

        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


class SafeTextLogFormatter(logging.Formatter):
    """Human-readable text formatter with request ID and sanitized exception output."""

    def format(self, record: logging.LogRecord) -> str:
        ts = _format_timestamp_utc(record.created)
        req_id = getattr(record, "request_id", None) or get_request_id() or "-"
        msg = redact_sensitive_log_text(record.getMessage())
        line = f"{ts} {record.levelname} {record.name} [req={req_id}] {msg}"
        safe_exc = _format_sanitized_exception(self, record)
        if safe_exc is not None:
            line = f"{line}\n{safe_exc}"
        return line


def build_log_formatter(log_format: str) -> logging.Formatter:
    """Build either `JsonLogFormatter` or `SafeTextLogFormatter`."""
    normalized = (log_format or "json").strip().lower()
    if normalized == "text":
        return SafeTextLogFormatter()
    return JsonLogFormatter()


def configure_logging(
    *,
    level: str = "INFO",
    log_format: str = "json",
) -> None:
    """Configure root stream handler idempotently without disturbing pytest `caplog`.

    Always installs secret redaction filters and clamps sensitive third-party
    transport DEBUG loggers to INFO+.
    """
    install_secret_log_protection(clamp_transport_debug=True)
    numeric_level = getattr(logging, level.strip().upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric_level)

    formatter = build_log_formatter(log_format)
    managed_handler: logging.Handler | None = None
    for handler in root.handlers:
        if getattr(handler, "_twiggy_managed", False):
            managed_handler = handler
            break

    if managed_handler is None:
        managed_handler = logging.StreamHandler(sys.stdout)
        managed_handler._twiggy_managed = True  # type: ignore[attr-defined]
        managed_handler.addFilter(SecretRedactionFilter())
        root.addHandler(managed_handler)

    managed_handler.setLevel(numeric_level)
    managed_handler.setFormatter(formatter)


# ---------------------------------------------------------------------------
# Bounded-cardinality in-process Prometheus metrics registry
# ---------------------------------------------------------------------------


def _escape_prom_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _normalize_method(method: str) -> str:
    upper = (method or "").strip().upper()
    return upper if upper in ALLOWED_HTTP_METHODS else "OTHER"


def _status_class(status_code: int) -> str:
    if 100 <= status_code < 600:
        return f"{status_code // 100}xx"
    return "other"


def _sanitize_route_template(template: str) -> str:
    """Replace any UUID/long-hex path segments so raw IDs never become metric labels."""
    cleaned = (template or "").strip()
    if not cleaned:
        return "_unmatched"
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    parts = []
    for seg in cleaned.split("/"):
        if _UUID_SEGMENT_RE.match(seg) or _HEX_ID_SEGMENT_RE.match(seg):
            parts.append("{id}")
        else:
            parts.append(seg)
    return "/".join(parts) or "/"


def resolve_route_label(scope: Mapping[str, Any]) -> str:
    """Extract matched FastAPI/Starlette route template (never raw request path)."""
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path.strip():
        return _sanitize_route_template(route_path)
    return "_unmatched"


class MetricsRegistry:
    """Thread-safe, dependency-free Prometheus-compatible HTTP metrics registry.

    Strict cardinality guarantees:
    - Route labels use matched route templates only, capped at `MAX_ROUTE_LABELS`
      (overflow collapses to `"_other"`).
    - Method labels restricted to `ALLOWED_HTTP_METHODS` + `"OTHER"`.
    - Status labels collapsed to `1xx`–`5xx` / `"other"`.
    - Never accepts user IDs, emails, order IDs, conversation IDs, or raw paths.
    """

    def __init__(
        self,
        *,
        buckets: tuple[float, ...] = DEFAULT_LATENCY_BUCKETS,
        max_route_labels: int = MAX_ROUTE_LABELS,
    ) -> None:
        self._buckets = tuple(sorted(buckets))
        self._max_route_labels = max_route_labels
        self._lock = threading.Lock()
        self._known_routes: set[str] = set()
        self._requests_total: dict[tuple[str, str, str], int] = {}
        self._duration_buckets: dict[tuple[str, str], list[int]] = {}
        self._duration_sum: dict[tuple[str, str], float] = {}
        self._duration_count: dict[tuple[str, str], int] = {}
        self._in_flight: int = 0
        # Batch 2 domain/subsystem bounded metrics
        self._chat_total: dict[str, int] = {}
        self._chat_duration_sum: dict[str, float] = {}
        self._chat_duration_count: dict[str, int] = {}
        self._llm_total: dict[str, int] = {}
        self._llm_duration_sum: float = 0.0
        self._llm_duration_count: int = 0
        self._llm_tokens: dict[str, int] = {}
        self._mcp_calls: dict[tuple[str, str, str], int] = {}
        self._mcp_duration_sum: dict[tuple[str, str], float] = {}
        self._mcp_duration_count: dict[tuple[str, str], int] = {}
        self._mcp_retries: dict[str, int] = {}
        self._rate_limit_events: dict[tuple[str, str], int] = {}
        self._db_slow_queries: dict[str, int] = {}
        self._agent_node_duration_sum: dict[str, float] = {}
        self._agent_node_duration_count: dict[str, int] = {}
        self._agent_node_errors: dict[str, int] = {}
        self._timeouts_total: dict[str, int] = {}
        self._readiness_failures: dict[str, int] = {}

    def _bound_route(self, raw_route: str) -> str:
        route = _sanitize_route_template(raw_route) if raw_route not in ("_unmatched", "_other") else raw_route
        if route in self._known_routes:
            return route
        if len(self._known_routes) >= self._max_route_labels:
            return "_other"
        self._known_routes.add(route)
        return route

    def inc_in_flight(self) -> None:
        with self._lock:
            self._in_flight += 1

    def dec_in_flight(self) -> None:
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1

    def record_http_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> str:
        """Record one completed HTTP request and return the bounded `(route)` label used."""
        norm_method = _normalize_method(method)
        norm_status = _status_class(status_code)
        safe_duration = max(0.0, float(duration_seconds))

        with self._lock:
            bounded_route = self._bound_route(route)
            counter_key = (norm_method, bounded_route, norm_status)
            self._requests_total[counter_key] = (
                self._requests_total.get(counter_key, 0) + 1
            )

            hist_key = (norm_method, bounded_route)
            bucket_counts = self._duration_buckets.get(hist_key)
            if bucket_counts is None:
                bucket_counts = [0] * len(self._buckets)
                self._duration_buckets[hist_key] = bucket_counts
            for idx, upper in enumerate(self._buckets):
                if safe_duration <= upper:
                    bucket_counts[idx] += 1
            self._duration_sum[hist_key] = (
                self._duration_sum.get(hist_key, 0.0) + safe_duration
            )
            self._duration_count[hist_key] = (
                self._duration_count.get(hist_key, 0) + 1
            )
            return bounded_route

    def record_chat_request(self, *, outcome: str, duration_seconds: float) -> None:
        safe_outcome = outcome if outcome in ALLOWED_CHAT_OUTCOMES else "error"
        safe_dur = max(0.0, float(duration_seconds))
        with self._lock:
            self._chat_total[safe_outcome] = self._chat_total.get(safe_outcome, 0) + 1
            self._chat_duration_sum[safe_outcome] = (
                self._chat_duration_sum.get(safe_outcome, 0.0) + safe_dur
            )
            self._chat_duration_count[safe_outcome] = (
                self._chat_duration_count.get(safe_outcome, 0) + 1
            )

    def record_llm_call(
        self,
        *,
        status: str,
        duration_seconds: float,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
    ) -> None:
        safe_status = status if status in ALLOWED_LLM_STATUSES else "provider_error"
        safe_dur = max(0.0, float(duration_seconds))
        with self._lock:
            self._llm_total[safe_status] = self._llm_total.get(safe_status, 0) + 1
            self._llm_duration_sum += safe_dur
            self._llm_duration_count += 1
            for kind, val in (
                ("input", input_tokens),
                ("output", output_tokens),
                ("total", total_tokens),
            ):
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    self._llm_tokens[kind] = self._llm_tokens.get(kind, 0) + val

    def record_mcp_tool_call(
        self,
        *,
        side: str,
        tool_name: str,
        outcome: str,
        duration_seconds: float,
        retried: bool = False,
    ) -> None:
        safe_side = side if side in ALLOWED_MCP_SIDES else "server"
        safe_tool = tool_name if tool_name in ALLOWED_MCP_TOOLS else "other"
        safe_outcome = outcome if outcome in ALLOWED_MCP_OUTCOMES else "error"
        safe_dur = max(0.0, float(duration_seconds))
        with self._lock:
            key = (safe_side, safe_tool, safe_outcome)
            self._mcp_calls[key] = self._mcp_calls.get(key, 0) + 1
            dkey = (safe_side, safe_tool)
            self._mcp_duration_sum[dkey] = self._mcp_duration_sum.get(dkey, 0.0) + safe_dur
            self._mcp_duration_count[dkey] = self._mcp_duration_count.get(dkey, 0) + 1
            if retried:
                self._mcp_retries[safe_tool] = self._mcp_retries.get(safe_tool, 0) + 1

    def record_rate_limit_event(self, *, bucket: str, outcome: str) -> None:
        safe_bucket = bucket if bucket in ("eval_token", "profile_create", "auth", "chat", "order_write") else "other"
        safe_outcome = outcome if outcome in ALLOWED_RATE_LIMIT_OUTCOMES else "error"
        with self._lock:
            key = (safe_bucket, safe_outcome)
            self._rate_limit_events[key] = self._rate_limit_events.get(key, 0) + 1

    def record_db_slow_query(self, *, operation: str) -> None:
        op = operation.strip().upper()
        safe_op = op if op in ALLOWED_SQL_OPS else "OTHER"
        with self._lock:
            self._db_slow_queries[safe_op] = self._db_slow_queries.get(safe_op, 0) + 1

    def record_agent_node(
        self,
        *,
        node_name: str,
        duration_seconds: float,
        ok: bool = True,
    ) -> None:
        safe_node = node_name if node_name in ALLOWED_AGENT_NODES else "other"
        safe_dur = max(0.0, float(duration_seconds))
        with self._lock:
            self._agent_node_duration_sum[safe_node] = (
                self._agent_node_duration_sum.get(safe_node, 0.0) + safe_dur
            )
            self._agent_node_duration_count[safe_node] = (
                self._agent_node_duration_count.get(safe_node, 0) + 1
            )
            if not ok:
                self._agent_node_errors[safe_node] = (
                    self._agent_node_errors.get(safe_node, 0) + 1
                )

    def record_timeout(self, *, component: str) -> None:
        safe_comp = component if component in ALLOWED_TIMEOUT_COMPONENTS else "chat"
        with self._lock:
            self._timeouts_total[safe_comp] = self._timeouts_total.get(safe_comp, 0) + 1

    def record_readiness_failure(self, *, dependency: str) -> None:
        safe_dep = dependency if dependency in ALLOWED_READINESS_DEPS else "other"
        with self._lock:
            self._readiness_failures[safe_dep] = (
                self._readiness_failures.get(safe_dep, 0) + 1
            )

    def render_prometheus(self) -> str:
        """Render all tracked metrics in Prometheus text exposition format `0.0.4`."""
        lines: list[str] = [
            "# HELP twiggy_http_requests_total Total HTTP requests handled.",
            "# TYPE twiggy_http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status_class), count in sorted(
                self._requests_total.items()
            ):
                lines.append(
                    "twiggy_http_requests_total{"
                    f'method="{_escape_prom_label(method)}",'
                    f'route="{_escape_prom_label(route)}",'
                    f'status_class="{_escape_prom_label(status_class)}"'
                    f"}} {count}"
                )

            lines.extend(
                [
                    "# HELP twiggy_http_requests_in_flight Current in-flight HTTP requests.",
                    "# TYPE twiggy_http_requests_in_flight gauge",
                    f"twiggy_http_requests_in_flight {self._in_flight}",
                    "# HELP twiggy_http_request_duration_seconds HTTP request latency histogram in seconds.",
                    "# TYPE twiggy_http_request_duration_seconds histogram",
                ]
            )
            for (method, route) in sorted(self._duration_count.keys()):
                m_esc = _escape_prom_label(method)
                r_esc = _escape_prom_label(route)
                counts = self._duration_buckets[(method, route)]
                for upper, b_count in zip(self._buckets, counts):
                    lines.append(
                        "twiggy_http_request_duration_seconds_bucket{"
                        f'method="{m_esc}",route="{r_esc}",le="{upper}"'
                        f"}} {b_count}"
                    )
                total_count = self._duration_count[(method, route)]
                total_sum = self._duration_sum[(method, route)]
                lines.append(
                    "twiggy_http_request_duration_seconds_bucket{"
                    f'method="{m_esc}",route="{r_esc}",le="+Inf"'
                    f"}} {total_count}"
                )
                lines.append(
                    "twiggy_http_request_duration_seconds_sum{"
                    f'method="{m_esc}",route="{r_esc}"'
                    f"}} {total_sum:.6f}"
                )
                lines.append(
                    "twiggy_http_request_duration_seconds_count{"
                    f'method="{m_esc}",route="{r_esc}"'
                    f"}} {total_count}"
                )

            if self._chat_total:
                lines.append("# HELP twiggy_chat_requests_total Total /api/chat requests by outcome.")
                lines.append("# TYPE twiggy_chat_requests_total counter")
                for outcome, cnt in sorted(self._chat_total.items()):
                    lines.append(f'twiggy_chat_requests_total{{outcome="{outcome}"}} {cnt}')
                lines.append("# HELP twiggy_chat_duration_seconds Total /api/chat duration summary.")
                lines.append("# TYPE twiggy_chat_duration_seconds summary")
                for outcome in sorted(self._chat_duration_count.keys()):
                    lines.append(f'twiggy_chat_duration_seconds_sum{{outcome="{outcome}"}} {self._chat_duration_sum[outcome]:.6f}')
                    lines.append(f'twiggy_chat_duration_seconds_count{{outcome="{outcome}"}} {self._chat_duration_count[outcome]}')

            if self._llm_total:
                lines.append("# HELP twiggy_llm_requests_total Total LLM calls by status.")
                lines.append("# TYPE twiggy_llm_requests_total counter")
                for st, cnt in sorted(self._llm_total.items()):
                    lines.append(f'twiggy_llm_requests_total{{status="{st}"}} {cnt}')
                lines.append("# HELP twiggy_llm_duration_seconds LLM invocation latency summary.")
                lines.append("# TYPE twiggy_llm_duration_seconds summary")
                lines.append(f"twiggy_llm_duration_seconds_sum {self._llm_duration_sum:.6f}")
                lines.append(f"twiggy_llm_duration_seconds_count {self._llm_duration_count}")

            if self._llm_tokens:
                lines.append("# HELP twiggy_llm_tokens_total Total LLM tokens reported by provider.")
                lines.append("# TYPE twiggy_llm_tokens_total counter")
                for kind, cnt in sorted(self._llm_tokens.items()):
                    lines.append(f'twiggy_llm_tokens_total{{kind="{kind}"}} {cnt}')

            if self._mcp_calls:
                lines.append("# HELP twiggy_mcp_tool_calls_total Total MCP tool calls.")
                lines.append("# TYPE twiggy_mcp_tool_calls_total counter")
                for (side, tool, outcome), cnt in sorted(self._mcp_calls.items()):
                    lines.append(f'twiggy_mcp_tool_calls_total{{side="{side}",tool="{tool}",outcome="{outcome}"}} {cnt}')
                lines.append("# HELP twiggy_mcp_tool_duration_seconds MCP tool latency summary.")
                lines.append("# TYPE twiggy_mcp_tool_duration_seconds summary")
                for (side, tool) in sorted(self._mcp_duration_count.keys()):
                    lines.append(f'twiggy_mcp_tool_duration_seconds_sum{{side="{side}",tool="{tool}"}} {self._mcp_duration_sum[(side, tool)]:.6f}')
                    lines.append(f'twiggy_mcp_tool_duration_seconds_count{{side="{side}",tool="{tool}"}} {self._mcp_duration_count[(side, tool)]}')

            if self._mcp_retries:
                lines.append("# HELP twiggy_mcp_retries_total Total MCP read retries.")
                lines.append("# TYPE twiggy_mcp_retries_total counter")
                for tool, cnt in sorted(self._mcp_retries.items()):
                    lines.append(f'twiggy_mcp_retries_total{{tool="{tool}"}} {cnt}')

            if self._rate_limit_events:
                lines.append("# HELP twiggy_rate_limit_events_total Rate limiter evaluations by bucket and outcome.")
                lines.append("# TYPE twiggy_rate_limit_events_total counter")
                for (bucket, outcome), cnt in sorted(self._rate_limit_events.items()):
                    lines.append(f'twiggy_rate_limit_events_total{{bucket="{bucket}",outcome="{outcome}"}} {cnt}')

            if self._db_slow_queries:
                lines.append("# HELP twiggy_db_slow_queries_total Slow SQL queries exceeding configured threshold.")
                lines.append("# TYPE twiggy_db_slow_queries_total counter")
                for op, cnt in sorted(self._db_slow_queries.items()):
                    lines.append(f'twiggy_db_slow_queries_total{{operation="{op}"}} {cnt}')

            if self._agent_node_duration_count:
                lines.append("# HELP twiggy_agent_node_duration_seconds LangGraph node duration summary.")
                lines.append("# TYPE twiggy_agent_node_duration_seconds summary")
                for node in sorted(self._agent_node_duration_count.keys()):
                    lines.append(f'twiggy_agent_node_duration_seconds_sum{{node="{node}"}} {self._agent_node_duration_sum[node]:.6f}')
                    lines.append(f'twiggy_agent_node_duration_seconds_count{{node="{node}"}} {self._agent_node_duration_count[node]}')

            if self._agent_node_errors:
                lines.append("# HELP twiggy_agent_node_errors_total LangGraph node errors.")
                lines.append("# TYPE twiggy_agent_node_errors_total counter")
                for node, cnt in sorted(self._agent_node_errors.items()):
                    lines.append(f'twiggy_agent_node_errors_total{{node="{node}"}} {cnt}')

            if self._timeouts_total:
                lines.append("# HELP twiggy_timeouts_total Total timeouts by component.")
                lines.append("# TYPE twiggy_timeouts_total counter")
                for comp, cnt in sorted(self._timeouts_total.items()):
                    lines.append(f'twiggy_timeouts_total{{component="{comp}"}} {cnt}')

            if self._readiness_failures:
                lines.append("# HELP twiggy_readiness_failures_total Readiness probe dependency failures.")
                lines.append("# TYPE twiggy_readiness_failures_total counter")
                for dep, cnt in sorted(self._readiness_failures.items()):
                    lines.append(f'twiggy_readiness_failures_total{{dependency="{dep}"}} {cnt}')

        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        """Clear all recorded metrics (intended for unit tests)."""
        with self._lock:
            self._known_routes.clear()
            self._requests_total.clear()
            self._duration_buckets.clear()
            self._duration_sum.clear()
            self._duration_count.clear()
            self._in_flight = 0
            self._chat_total.clear()
            self._chat_duration_sum.clear()
            self._chat_duration_count.clear()
            self._llm_total.clear()
            self._llm_duration_sum = 0.0
            self._llm_duration_count = 0
            self._llm_tokens.clear()
            self._mcp_calls.clear()
            self._mcp_duration_sum.clear()
            self._mcp_duration_count.clear()
            self._mcp_retries.clear()
            self._rate_limit_events.clear()
            self._db_slow_queries.clear()
            self._agent_node_duration_sum.clear()
            self._agent_node_duration_count.clear()
            self._agent_node_errors.clear()
            self._timeouts_total.clear()
            self._readiness_failures.clear()


_default_metrics_registry = MetricsRegistry()
_active_metrics_registry: MetricsRegistry = _default_metrics_registry


def get_metrics_registry() -> MetricsRegistry:
    """Return the active in-process metrics registry."""
    return _active_metrics_registry


def set_metrics_registry(registry: MetricsRegistry) -> None:
    """Set the active process-wide metrics registry (used by `create_app()`)."""
    global _active_metrics_registry
    _active_metrics_registry = registry
