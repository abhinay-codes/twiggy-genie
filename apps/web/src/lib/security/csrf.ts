import "server-only";

import { getServerEnv } from "./env";

const STATE_CHANGING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

function normalizeOrigin(raw: string): string | null {
  try {
    return new URL(raw).origin.toLowerCase();
  } catch {
    return null;
  }
}

/**
 * Validate `Origin` (and `Sec-Fetch-Site` when present) on state-changing BFF requests
 * to defend against CSRF. Always fails closed when Origin is missing or mismatched.
 */
export function isValidCsrfOrigin(request: Request): boolean {
  if (!STATE_CHANGING_METHODS.has(request.method.toUpperCase())) {
    return true;
  }

  const fetchSite = request.headers.get("sec-fetch-site")?.toLowerCase();
  if (fetchSite && fetchSite !== "same-origin" && fetchSite !== "none") {
    return false;
  }

  const rawOrigin = request.headers.get("origin");
  if (!rawOrigin) {
    return false;
  }
  const requestOrigin = normalizeOrigin(rawOrigin);
  if (!requestOrigin) {
    return false;
  }

  const allowedOrigins = new Set<string>();
  const isProd = process.env.NODE_ENV === "production";

  try {
    const { APP_ORIGIN } = getServerEnv();
    if (APP_ORIGIN) {
      const normalized = normalizeOrigin(APP_ORIGIN);
      if (normalized) allowedOrigins.add(normalized);
    }
  } catch {
    if (isProd) {
      return false;
    }
    // Allow fallback to explicit Host comparison in unit/local contexts without full env.
  }

  // Fail closed in production when APP_ORIGIN is missing or invalid (never trust forwarded Host headers).
  if (isProd && allowedOrigins.size === 0) {
    return false;
  }

  if (allowedOrigins.size === 0) {
    const host =
      request.headers.get("x-forwarded-host") ?? request.headers.get("host");
    if (host) {
      const proto =
        request.headers.get("x-forwarded-proto") ??
        (request.url.startsWith("https://") ? "https" : "http");
      const hostOrigin = normalizeOrigin(`${proto}://${host}`);
      if (hostOrigin) allowedOrigins.add(hostOrigin);
    }
  }

  return allowedOrigins.has(requestOrigin);
}
