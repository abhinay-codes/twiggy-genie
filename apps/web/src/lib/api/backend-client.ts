import "server-only";

import { getServerEnv } from "@/lib/security/env";
import { normalizeApiError, normalizeNetworkError } from "./errors";

export interface BackendFetchOptions {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  /** Explicit allowlisted backend path beginning with `/` (never forward arbitrary user URLs). */
  path: string;
  body?: unknown;
  bearerToken?: string;
  requestId?: string;
  timeoutMs?: number;
  cache?: RequestCache;
}

export interface BackendFetchResult<T> {
  data: T;
  status: number;
  requestId: string | null;
}

// 45s default gives headroom for Render Free cold starts while staying under Vercel's 60s limit.
export const DEFAULT_BACKEND_TIMEOUT_MS = 45_000;

/**
 * Server-only helper for Next.js BFF Route Handlers and Server Components calling FastAPI.
 * Enforces `BACKEND_API_URL` origin, passes optional bearer tokens exclusively server-side,
 * and never logs tokens or payloads.
 */
export async function backendFetch<T>(
  options: BackendFetchOptions,
): Promise<BackendFetchResult<T>> {
  if (!options.path.startsWith("/") || options.path.startsWith("//")) {
    throw new Error("backendFetch path must be a single-slash relative backend path.");
  }

  const { BACKEND_API_URL } = getServerEnv();
  const targetUrl = `${BACKEND_API_URL}${options.path}`;
  const headers = new Headers({ Accept: "application/json" });

  if (options.requestId) {
    headers.set("X-Request-ID", options.requestId);
  }
  if (options.bearerToken) {
    headers.set("Authorization", `Bearer ${options.bearerToken}`);
  }

  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(targetUrl, {
      method: options.method ?? "GET",
      headers,
      body,
      cache: options.cache ?? "no-store",
      signal: AbortSignal.timeout(options.timeoutMs ?? DEFAULT_BACKEND_TIMEOUT_MS),
    });
  } catch (error) {
    throw normalizeNetworkError(error, options.requestId ?? null);
  }

  const responseRequestId =
    response.headers.get("x-request-id") ?? options.requestId ?? null;
  const contentType = response.headers.get("content-type") ?? "";
  let payload: unknown = null;
  if (contentType.includes("application/json")) {
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    throw normalizeApiError(response.status, payload, response.headers);
  }

  return {
    data: payload as T,
    status: response.status,
    requestId: responseRequestId,
  };
}
