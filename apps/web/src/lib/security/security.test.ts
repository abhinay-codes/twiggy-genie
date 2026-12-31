import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));

import { getSafeRequestId, handleBackendError } from "../auth/bff";
import { sealSession, toPublicSessionInfo, unsealSession } from "../auth/session";
import { sanitizeRedirectPath } from "../schemas/auth";
import { isValidCsrfOrigin } from "./csrf";

const TEST_SECRET = "test-session-cookie-secret-minimum-32-chars!!";
const ORIGINAL_NODE_ENV = process.env.NODE_ENV;
const ORIGINAL_APP_ORIGIN = process.env.APP_ORIGIN;
const ORIGINAL_BACKEND_URL = process.env.BACKEND_API_URL;
const ORIGINAL_COOKIE_SECRET = process.env.SESSION_COOKIE_SECRET;

function restoreEnv() {
  Object.assign(process.env, { NODE_ENV: ORIGINAL_NODE_ENV });
  if (ORIGINAL_APP_ORIGIN === undefined) delete process.env.APP_ORIGIN;
  else process.env.APP_ORIGIN = ORIGINAL_APP_ORIGIN;
  if (ORIGINAL_BACKEND_URL === undefined) delete process.env.BACKEND_API_URL;
  else process.env.BACKEND_API_URL = ORIGINAL_BACKEND_URL;
  if (ORIGINAL_COOKIE_SECRET === undefined) delete process.env.SESSION_COOKIE_SECRET;
  else process.env.SESSION_COOKIE_SECRET = ORIGINAL_COOKIE_SECRET;
}

describe("CSRF origin validation", () => {
  afterEach(() => {
    restoreEnv();
    vi.resetModules();
  });

  it("allows safe read methods and rejects missing or cross-origin mutations", async () => {
    const { isValidCsrfOrigin: check } = await import("./csrf");

    expect(check(new Request("http://localhost:3000/api/cart", { method: "GET" }))).toBe(true);
    expect(
      check(
        new Request("http://localhost:3000/api/orders", {
          method: "POST",
          headers: {},
        }),
      ),
    ).toBe(false);
    expect(
      check(
        new Request("http://localhost:3000/api/orders", {
          method: "POST",
          headers: {
            origin: "https://evil.example",
            host: "localhost:3000",
          },
        }),
      ),
    ).toBe(false);
    expect(
      check(
        new Request("http://localhost:3000/api/orders", {
          method: "DELETE",
          headers: {
            origin: "http://localhost:3000",
            host: "localhost:3000",
            "sec-fetch-site": "cross-site",
          },
        }),
      ),
    ).toBe(false);
  });

  it("fails closed in production when APP_ORIGIN is missing even with spoofed X-Forwarded-Host", async () => {
    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "https://api.twiggy.example",
      SESSION_COOKIE_SECRET: TEST_SECRET,
    });
    delete process.env.APP_ORIGIN;
    const { isValidCsrfOrigin: checkProd } = await import("./csrf");

    expect(
      checkProd(
        new Request("https://app.twiggy.example/api/orders", {
          method: "POST",
          headers: {
            origin: "https://spoofed.example",
            "x-forwarded-host": "spoofed.example",
            "x-forwarded-proto": "https",
          },
        }),
      ),
    ).toBe(false);
  });

  it("accepts exact matching APP_ORIGIN in production and rejects mismatches", async () => {
    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "https://api.twiggy.example",
      SESSION_COOKIE_SECRET: TEST_SECRET,
      APP_ORIGIN: "https://app.twiggy.example",
    });
    const { isValidCsrfOrigin: checkProd } = await import("./csrf");

    expect(
      checkProd(
        new Request("https://app.twiggy.example/api/orders", {
          method: "POST",
          headers: {
            origin: "https://app.twiggy.example",
            "sec-fetch-site": "same-origin",
          },
        }),
      ),
    ).toBe(true);

    expect(
      checkProd(
        new Request("https://app.twiggy.example/api/orders", {
          method: "POST",
          headers: {
            origin: "https://evil.example",
            "sec-fetch-site": "same-origin",
          },
        }),
      ),
    ).toBe(false);
  });

  it("exposes isValidCsrfOrigin for static sanity", () => {
    expect(typeof isValidCsrfOrigin).toBe("function");
  });
});

describe("AES-256-GCM session cookie helpers", () => {
  const validPayload = {
    accessToken: "secret-bearer-token-value",
    userId: "11111111-1111-4111-8111-111111111111",
    tokenScope: "api" as const,
    expiresAt: new Date(Date.now() + 3_600_000).toISOString(),
  };

  it("round-trips valid payloads and projects only non-sensitive fields", () => {
    const sealed = sealSession(validPayload, TEST_SECRET);
    expect(sealed).not.toContain(validPayload.accessToken);
    const unsealed = unsealSession(sealed, TEST_SECRET);
    expect(unsealed).toEqual(validPayload);

    const pub = toPublicSessionInfo(unsealed);
    expect(pub).toEqual({
      userId: validPayload.userId,
      tokenScope: "api",
      expiresAt: validPayload.expiresAt,
    });
    expect(pub).not.toHaveProperty("accessToken");
  });

  it("rejects tampered, wrong-secret, malformed, and expired cookies", () => {
    const sealed = sealSession(validPayload, TEST_SECRET);
    const tampered =
      sealed.slice(0, -1) + (sealed.endsWith("A") ? "B" : "A");

    expect(unsealSession(tampered, TEST_SECRET)).toBeNull();
    expect(unsealSession(sealed, "different-secret-minimum-32-characters!")).toBeNull();
    expect(unsealSession("not-valid-base64url!", TEST_SECRET)).toBeNull();
    expect(unsealSession(undefined, TEST_SECRET)).toBeNull();

    const expired = sealSession(
      {
        ...validPayload,
        expiresAt: new Date(Date.now() - 60_000).toISOString(),
      },
      TEST_SECRET,
    );
    expect(unsealSession(expired, TEST_SECRET)).toBeNull();
  });
});

describe("BFF request correlation and unexpected error logging", () => {
  it("preserves valid X-Request-ID and replaces malformed or overlong values", () => {
    const valid = getSafeRequestId(
      new Request("http://localhost:3000/api/chat", {
        headers: { "x-request-id": "trace.client-42" },
      }),
    );
    expect(valid).toBe("trace.client-42");

    const invalid = getSafeRequestId(
      new Request("http://localhost:3000/api/chat", {
        headers: { "x-request-id": "bad header value!" },
      }),
    );
    expect(invalid).not.toBe("bad header value!");
    expect(invalid).toMatch(/^[A-Za-z0-9._-]{1,64}$/);

    const tooLong = getSafeRequestId(
      new Request("http://localhost:3000/api/chat", {
        headers: { "x-request-id": "a".repeat(65) },
      }),
    );
    expect(tooLong.length).toBeLessThanOrEqual(64);
  });

  it("logs secret-free structured metadata for unexpected non-ApiError exceptions", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      const secret = "SUPER_SECRET_BEARER_TOKEN_XYZ";
      const response = await handleBackendError(
        new TypeError(`Network exploded with Bearer ${secret}`),
        "req-bff-500",
      );

      expect(response.status).toBe(500);
      expect(response.headers.get("x-request-id")).toBe("req-bff-500");
      expect(response.headers.get("cache-control")).toBe("no-store");
      expect(await response.json()).toEqual({
        detail: "Unable to complete request right now. Please try again shortly.",
        code: "INTERNAL_ERROR",
      });

      expect(errorSpy).toHaveBeenCalledTimes(1);
      const rawLog = String(errorSpy.mock.calls[0]?.[0] ?? "");
      expect(rawLog).not.toContain(secret);
      expect(rawLog).not.toContain("Network exploded");
      expect(JSON.parse(rawLog)).toEqual({
        event: "bff_unexpected_error",
        request_id: "req-bff-500",
        error_type: "TypeError",
      });
    } finally {
      errorSpy.mockRestore();
    }
  });
});

describe("Production server env hardening and redirect sanitization", () => {
  afterEach(() => {
    restoreEnv();
    vi.resetModules();
  });

  it("rejects placeholder SESSION_COOKIE_SECRET and non-HTTPS/missing APP_ORIGIN in production", async () => {
    const placeholder = "REPLACE_WITH_A_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS";

    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "http://backend:8000",
      SESSION_COOKIE_SECRET: placeholder,
      APP_ORIGIN: "https://app.twiggy.example",
    });
    const { getServerEnv: getEnvPlaceholder } = await import("./env");
    expect(() => getEnvPlaceholder()).toThrow(/SESSION_COOKIE_SECRET/);
    expect(() => getEnvPlaceholder()).not.toThrow(placeholder);

    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "http://backend:8000",
      SESSION_COOKIE_SECRET: TEST_SECRET,
      APP_ORIGIN: "http://app.twiggy.example",
    });
    const { getServerEnv: getEnvHttp } = await import("./env");
    expect(() => getEnvHttp()).toThrow(/APP_ORIGIN/);

    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "http://backend:8000",
      SESSION_COOKIE_SECRET: TEST_SECRET,
    });
    delete process.env.APP_ORIGIN;
    const { getServerEnv: getEnvMissing } = await import("./env");
    expect(() => getEnvMissing()).toThrow(/APP_ORIGIN/);

    vi.resetModules();
    Object.assign(process.env, {
      NODE_ENV: "production",
      BACKEND_API_URL: "http://backend:8000",
      SESSION_COOKIE_SECRET: TEST_SECRET,
      APP_ORIGIN: "https://app.twiggy.example",
    });
    const { getServerEnv: getEnvValid } = await import("./env");
    expect(getEnvValid().APP_ORIGIN).toBe("https://app.twiggy.example");
  });

  it("blocks protocol-relative, backslash, and control-character redirects", () => {
    expect(sanitizeRedirectPath("/orders/123")).toBe("/orders/123");
    expect(sanitizeRedirectPath("//evil.example")).toBe("/profile");
    expect(sanitizeRedirectPath("/\\evil.example")).toBe("/profile");
    expect(sanitizeRedirectPath("/ok\r\nLocation: https://evil.example")).toBe("/profile");
  });
});
