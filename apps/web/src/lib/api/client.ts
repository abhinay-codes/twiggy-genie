import { normalizeApiError, normalizeNetworkError } from "./errors";

export interface ApiFetchOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  timeoutMs?: number;
}

export interface ApiResult<T> {
  data: T;
  status: number;
  requestId: string | null;
}

// 50s default gives 5s browser headroom above the 45s BFF backend timeout.
export const DEFAULT_TIMEOUT_MS = 50_000;

export function generateRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `web-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

async function safeParseJson(response: Response): Promise<unknown> {
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("application/json")) {
    return null;
  }
  try {
    return await response.json();
  } catch {
    return null;
  }
}

/**
 * Browser-safe fetch wrapper for same-origin Next.js BFF Route Handlers (`/api/...`).
 * Never attaches or handles raw bearer tokens — authentication lives exclusively in
 * the server-side HttpOnly session cookie.
 */
export async function apiFetch<T>(
  path: string,
  options: ApiFetchOptions = {},
): Promise<ApiResult<T>> {
  if (!path.startsWith("/")) {
    throw new Error("apiFetch path must be a relative same-origin path starting with '/'.");
  }

  const requestId = generateRequestId();
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  headers.set("X-Request-ID", requestId);

  let encodedBody: BodyInit | undefined;
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    encodedBody = JSON.stringify(options.body);
  }

  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const signal =
    options.signal ??
    (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
      ? AbortSignal.timeout(timeoutMs)
      : undefined);

  let response: Response;
  try {
    response = await fetch(path, {
      ...options,
      headers,
      body: encodedBody,
      credentials: "same-origin",
      cache: options.cache ?? "no-store",
      signal,
    });
  } catch (error) {
    throw normalizeNetworkError(error, requestId);
  }

  const responseRequestId = response.headers.get("x-request-id") ?? requestId;
  const payload = await safeParseJson(response);

  if (!response.ok) {
    throw normalizeApiError(response.status, payload, response.headers);
  }

  return {
    data: payload as T,
    status: response.status,
    requestId: responseRequestId,
  };
}
