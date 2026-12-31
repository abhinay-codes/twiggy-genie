/**
 * Normalized API error model covering all Twiggy Genie FastAPI error envelopes:
 * 1. `{"detail": "..."}`
 * 2. `{"detail": "...", "code": "...", "details": {...}}` (DomainError)
 * 3. `{"detail": {"detail": "...", "code": "...", "details": {...}}}` (chat.py 409/504)
 * 4. `{"detail": [{"loc": [...], "msg": "..."}]}` (Pydantic 422 validation errors)
 * Plus network failures, timeouts, and Retry-After handling on 429.
 */

export type ApiErrorKind =
  | "unauthorized"
  | "forbidden"
  | "not_found"
  | "conflict"
  | "validation"
  | "rate_limited"
  | "payload_too_large"
  | "unavailable"
  | "timeout"
  | "network"
  | "server"
  | "unknown";

export interface NormalizedApiError {
  status: number;
  kind: ApiErrorKind;
  code: string;
  message: string;
  details: Record<string, unknown> | null;
  requestId: string | null;
  retryAfterSeconds: number | null;
}

export class ApiError extends Error implements NormalizedApiError {
  readonly status: number;
  readonly kind: ApiErrorKind;
  readonly code: string;
  readonly message: string;
  readonly details: Record<string, unknown> | null;
  readonly requestId: string | null;
  readonly retryAfterSeconds: number | null;

  constructor(payload: NormalizedApiError) {
    super(payload.message);
    this.name = "ApiError";
    this.status = payload.status;
    this.kind = payload.kind;
    this.code = payload.code;
    this.message = payload.message;
    this.details = payload.details;
    this.requestId = payload.requestId;
    this.retryAfterSeconds = payload.retryAfterSeconds;
  }
}

function classifyStatus(status: number): ApiErrorKind {
  if (status === 401) return "unauthorized";
  if (status === 403) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  if (status === 413) return "payload_too_large";
  if (status === 422 || status === 400) return "validation";
  if (status === 429) return "rate_limited";
  if (status === 503) return "unavailable";
  if (status === 504) return "timeout";
  if (status >= 500) return "server";
  return "unknown";
}

function defaultMessageForStatus(status: number): string {
  switch (status) {
    case 401:
      return "Your session has expired. Please sign in again.";
    case 403:
      return "You don't have permission to perform this action.";
    case 404:
      return "The requested item could not be found.";
    case 409:
      return "This request conflicts with the current state. Please refresh and try again.";
    case 413:
      return "The request payload is too large.";
    case 422:
      return "Please check your input and try again.";
    case 429:
      return "Too many requests right now. Please wait a moment and retry.";
    case 503:
      return "Service is temporarily unavailable. Please try again shortly.";
    case 504:
      return "The request timed out. Please try again.";
    default:
      return status >= 500
        ? "Something went wrong on the server. Please try again."
        : "The request could not be completed.";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseRetryAfter(headerValue: string | null): number | null {
  if (!headerValue) return null;
  const numeric = Number(headerValue);
  if (Number.isFinite(numeric) && numeric >= 0) {
    return Math.ceil(numeric);
  }
  const dateMs = Date.parse(headerValue);
  if (Number.isFinite(dateMs)) {
    return Math.max(0, Math.ceil((dateMs - Date.now()) / 1000));
  }
  return null;
}

function formatValidationArray(items: unknown[]): string {
  const messages = items
    .map((entry) => {
      if (!isRecord(entry)) return null;
      const msg = typeof entry.msg === "string" ? entry.msg : null;
      if (!msg) return null;
      const loc = Array.isArray(entry.loc)
        ? entry.loc
            .filter((part) => typeof part === "string" && part !== "body")
            .join(".")
        : "";
      return loc ? `${loc}: ${msg}` : msg;
    })
    .filter((m): m is string => Boolean(m));
  return messages.length > 0
    ? messages.join("; ")
    : "Please check your input and try again.";
}

export function normalizeApiError(
  status: number,
  body: unknown,
  headers?: Headers,
): ApiError {
  const requestId = headers?.get("x-request-id") ?? null;
  const retryAfterSeconds = parseRetryAfter(headers?.get("retry-after") ?? null);
  const kind = classifyStatus(status);
  let code = kind.toUpperCase();
  let message = defaultMessageForStatus(status);
  let details: Record<string, unknown> | null = null;

  if (isRecord(body)) {
    if (typeof body.code === "string" && body.code.trim()) {
      code = body.code;
    }
    if (isRecord(body.details)) {
      details = body.details;
    }

    if (typeof body.detail === "string" && body.detail.trim()) {
      message = body.detail;
    } else if (Array.isArray(body.detail)) {
      code = "VALIDATION_ERROR";
      message = formatValidationArray(body.detail);
    } else if (isRecord(body.detail)) {
      // Handles FastAPI HTTPException(detail={"detail": ..., "code": ..., "details": ...}).
      if (typeof body.detail.code === "string" && body.detail.code.trim()) {
        code = body.detail.code;
      }
      if (typeof body.detail.detail === "string" && body.detail.detail.trim()) {
        message = body.detail.detail;
      } else if (
        typeof body.detail.message === "string" &&
        body.detail.message.trim()
      ) {
        message = body.detail.message;
      }
      if (isRecord(body.detail.details)) {
        details = body.detail.details;
      }
    } else if (typeof body.message === "string" && body.message.trim()) {
      message = body.message;
    }
  }

  return new ApiError({
    status,
    kind,
    code,
    message,
    details,
    requestId,
    retryAfterSeconds,
  });
}

export function normalizeNetworkError(error: unknown, requestId: string | null): ApiError {
  if (error instanceof ApiError) {
    return error;
  }
  const isTimeout =
    error instanceof DOMException &&
    (error.name === "TimeoutError" || error.name === "AbortError");
  return new ApiError({
    status: isTimeout ? 504 : 0,
    kind: isTimeout ? "timeout" : "network",
    code: isTimeout ? "REQUEST_TIMEOUT" : "NETWORK_ERROR",
    message: isTimeout
      ? "The request took too long. Please try again."
      : "Unable to reach the server. Check your connection and try again.",
    details: null,
    requestId,
    retryAfterSeconds: null,
  });
}
