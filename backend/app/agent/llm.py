"""Google Gemini structured intent extraction wrapper (no silent provider fallback)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import ValidationError

from app.agent.config import AgentRuntimeConfig, get_agent_config
from app.agent.intent import ExtractedIntent
from app.agent.prompts import (
    INTENT_SYSTEM_PROMPT,
    format_untrusted_context,
    neutralize_untrusted_text,
)
from app.core.exceptions import DomainError
from app.core.observability import get_metrics_registry

logger = logging.getLogger(__name__)


class LLMConfigurationError(DomainError, RuntimeError):
    """Raised when Gemini API key or model configuration is missing."""

    default_code = "LLM_NOT_CONFIGURED"


class LLMOutputError(DomainError, ValueError):
    """Raised when Gemini returns invalid, empty, or malformed structured output."""

    default_code = "LLM_INVALID_OUTPUT"


class LLMProviderError(DomainError, RuntimeError):
    """Raised when Gemini times out or returns a provider error."""

    default_code = "LLM_PROVIDER_ERROR"


class IntentExtractor(Protocol):
    """Protocol implemented by `GeminiIntentExtractor` and deterministic test doubles."""

    async def extract_intent(
        self,
        user_message: str,
        *,
        profile: Mapping[str, Any] | None = None,
        selected_restaurant: Mapping[str, Any] | None = None,
        restaurant_candidates: list[dict[str, Any]] | None = None,
        has_menu_results: bool = False,
        menu_results: list[dict[str, Any]] | None = None,
        recent_messages: list[Any] | None = None,
        cart_snapshot: Mapping[str, Any] | None = None,
        active_order: Mapping[str, Any] | None = None,
        workflow_status: str | None = None,
    ) -> ExtractedIntent: ...


@dataclass(frozen=True, slots=True)
class LLMTokenUsage:
    """Optional secret-free LLM invocation telemetry (no prompts or API keys)."""

    model: str
    duration_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


TokenUsageCallback = Callable[[LLMTokenUsage], None]


def extract_usage_metadata(raw_message: Any) -> tuple[int | None, int | None, int | None]:
    """Safely extract `(input_tokens, output_tokens, total_tokens)` from a LangChain message."""
    meta = getattr(raw_message, "usage_metadata", None)
    if not isinstance(meta, Mapping):
        return None, None, None

    def _safe_int(val: Any) -> int | None:
        return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else None

    return (
        _safe_int(meta.get("input_tokens")),
        _safe_int(meta.get("output_tokens")),
        _safe_int(meta.get("total_tokens")),
    )


class GeminiIntentExtractor:
    """Lazy-initialized Google Gemini structured-output intent extractor.

    - Never logs API keys or raw sensitive request data.
    - Never silently switches to a different model provider.
    - Applies bounded timeout (`agent_llm_timeout_seconds`) and minimal retry (`max_retries=1`).
    - When `usage_callback` is provided, uses `include_raw=True` to capture
      `usage_metadata` safely while returning the exact same `ExtractedIntent`.
    """

    def __init__(
        self,
        config: AgentRuntimeConfig | None = None,
        *,
        usage_callback: TokenUsageCallback | None = None,
    ) -> None:
        self._config = config
        self._usage_callback = usage_callback
        self._runnable: Any | None = None

    def _get_runnable(self) -> Any:
        if self._runnable is not None:
            return self._runnable
        cfg = self._config if self._config is not None else get_agent_config()
        if cfg.gemini_api_key is None or not cfg.gemini_api_key.get_secret_value().strip():
            raise LLMConfigurationError("Gemini API key is not configured.")
        model = ChatGoogleGenerativeAI(
            model=cfg.gemini_model,
            google_api_key=cfg.gemini_api_key.get_secret_value(),
            temperature=0.0,
            timeout=cfg.llm_timeout_seconds,
            max_retries=1,
        )
        if self._usage_callback is not None:
            self._runnable = model.with_structured_output(ExtractedIntent, include_raw=True)
        else:
            self._runnable = model.with_structured_output(ExtractedIntent)
        return self._runnable

    def _emit_usage(
        self,
        *,
        duration_ms: float,
        raw_message: Any | None,
    ) -> None:
        if self._usage_callback is None:
            return
        cfg = self._config if self._config is not None else get_agent_config()
        in_tok, out_tok, tot_tok = extract_usage_metadata(raw_message)
        try:
            self._usage_callback(
                LLMTokenUsage(
                    model=cfg.gemini_model,
                    duration_ms=duration_ms,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                )
            )
        except Exception:
            logger.debug("Ignoring LLM usage callback failure.")

    async def extract_intent(
        self,
        user_message: str,
        *,
        profile: Mapping[str, Any] | None = None,
        selected_restaurant: Mapping[str, Any] | None = None,
        restaurant_candidates: list[dict[str, Any]] | None = None,
        has_menu_results: bool = False,
        menu_results: list[dict[str, Any]] | None = None,
        recent_messages: list[Any] | None = None,
        cart_snapshot: Mapping[str, Any] | None = None,
        active_order: Mapping[str, Any] | None = None,
        workflow_status: str | None = None,
    ) -> ExtractedIntent:
        runnable = self._get_runnable()
        context_block = format_untrusted_context(
            profile=profile,
            selected_restaurant=selected_restaurant,
            restaurant_candidates=restaurant_candidates or [],
            has_menu_results=has_menu_results,
            menu_results=menu_results,
            recent_messages=recent_messages,
            cart_snapshot=cart_snapshot,
            active_order=active_order,
            workflow_status=workflow_status,
        )
        safe_user_text = neutralize_untrusted_text(user_message)
        messages = [
            SystemMessage(content=INTENT_SYSTEM_PROMPT),
            HumanMessage(
                content=(
                    f"{context_block}\n\n"
                    f"Latest user message:\n{safe_user_text}"
                )
            ),
        ]
        registry = get_metrics_registry()
        logger.info("llm_request_start", extra={"event": "llm_request_start"})
        t0 = time.perf_counter()
        try:
            raw_result = await runnable.ainvoke(messages)
        except TimeoutError as exc:
            dur = max(0.0, time.perf_counter() - t0)
            registry.record_timeout(component="llm")
            registry.record_llm_call(status="timeout", duration_seconds=dur)
            logger.warning(
                "llm_request_failure",
                extra={
                    "event": "llm_request_failure",
                    "error_code": "LLM_TIMEOUT",
                    "duration_ms": round(dur * 1000.0, 2),
                },
            )
            raise LLMProviderError("The AI assistant timed out. Please try again.") from exc
        except (LLMConfigurationError, LLMOutputError) as exc:
            dur = max(0.0, time.perf_counter() - t0)
            status_label = "not_configured" if isinstance(exc, LLMConfigurationError) else "invalid_output"
            registry.record_llm_call(status=status_label, duration_seconds=dur)
            raise
        except Exception as exc:
            dur = max(0.0, time.perf_counter() - t0)
            registry.record_llm_call(status="provider_error", duration_seconds=dur)
            logger.warning(
                "llm_request_failure",
                extra={
                    "event": "llm_request_failure",
                    "error_code": type(exc).__name__,
                    "duration_ms": round(dur * 1000.0, 2),
                },
            )
            raise LLMProviderError(
                "The AI assistant is temporarily unavailable. Please try again."
            ) from exc

        duration_ms = (time.perf_counter() - t0) * 1000.0
        duration_s = max(0.0, duration_ms / 1000.0)
        # Unwrap `include_raw=True` envelope (`{"raw": AIMessage, "parsed": ..., "parsing_error": ...}`).
        if (
            self._usage_callback is not None
            and isinstance(raw_result, Mapping)
            and "raw" in raw_result
            and "parsed" in raw_result
        ):
            in_tok, out_tok, tot_tok = extract_usage_metadata(raw_result.get("raw"))
            self._emit_usage(duration_ms=duration_ms, raw_message=raw_result.get("raw"))
            if raw_result.get("parsing_error") is not None:
                registry.record_llm_call(
                    status="invalid_output",
                    duration_seconds=duration_s,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                )
                logger.warning(
                    "llm_request_failure",
                    extra={"event": "llm_request_failure", "error_code": "LLM_INVALID_OUTPUT"},
                )
                raise LLMOutputError(
                    "Could not understand the request structure. Please rephrase."
                )
            raw_result = raw_result.get("parsed")
        else:
            in_tok, out_tok, tot_tok = None, None, None
            if self._usage_callback is not None:
                self._emit_usage(duration_ms=duration_ms, raw_message=None)

        if isinstance(raw_result, ExtractedIntent):
            registry.record_llm_call(
                status="ok",
                duration_seconds=duration_s,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
            )
            logger.info(
                "llm_request_complete",
                extra={"event": "llm_request_complete", "duration_ms": round(duration_ms, 2)},
            )
            return raw_result
        if isinstance(raw_result, Mapping):
            try:
                parsed_intent = ExtractedIntent.model_validate(raw_result)
            except ValidationError as exc:
                registry.record_llm_call(status="invalid_output", duration_seconds=duration_s)
                logger.warning(
                    "llm_request_failure",
                    extra={"event": "llm_request_failure", "error_code": "LLM_INVALID_OUTPUT"},
                )
                raise LLMOutputError(
                    "Could not understand the request structure. Please rephrase."
                ) from exc
            registry.record_llm_call(
                status="ok",
                duration_seconds=duration_s,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
            )
            logger.info(
                "llm_request_complete",
                extra={"event": "llm_request_complete", "duration_ms": round(duration_ms, 2)},
            )
            return parsed_intent

        registry.record_llm_call(status="invalid_output", duration_seconds=duration_s)
        logger.warning(
            "llm_request_failure",
            extra={"event": "llm_request_failure", "error_code": "LLM_UNEXPECTED_TYPE"},
        )
        raise LLMOutputError(
            "Could not understand the request structure. Please rephrase."
        )
