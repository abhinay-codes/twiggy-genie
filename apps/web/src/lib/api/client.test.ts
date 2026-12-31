import { describe, expect, it, vi } from "vitest";

import { apiFetch, DEFAULT_TIMEOUT_MS } from "./client";
import { ApiError, normalizeApiError, normalizeNetworkError } from "./errors";

function mockJsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...headers,
    },
  });
}

describe("apiFetch & error normalization", () => {
  it("sends same-origin JSON requests with X-Request-ID and returns parsed payload", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      mockJsonResponse({ ok: true }, 200, { "x-request-id": "req-123" }),
    );

    const res = await apiFetch<{ ok: boolean }>("/api/cart", {
      method: "POST",
      body: { dish_id: "D0001" },
    });

    expect(res).toEqual({ data: { ok: true }, status: 200, requestId: "req-123" });
    const [url, init] = fetchSpy.mock.calls[0]!;
    expect(url).toBe("/api/cart");
    expect(init?.credentials).toBe("same-origin");
    expect(init?.cache).toBe("no-store");
    expect((init?.headers as Headers).get("X-Request-ID")).toBeTruthy();
  });

  it("rejects non-relative external paths", async () => {
    await expect(apiFetch("https://evil.example/api/cart")).rejects.toThrow(/relative/);
  });

  it("normalizes DomainError, nested detail, Pydantic 422, 401, and 429 Retry-After", () => {
    const domainErr = normalizeApiError(
      409,
      { detail: "Conversation busy", code: "CONVERSATION_BUSY" },
      new Headers({ "x-request-id": "r1" }),
    );
    expect(domainErr.code).toBe("CONVERSATION_BUSY");
    expect(domainErr.message).toBe("Conversation busy");
    expect(domainErr.requestId).toBe("r1");

    const nestedErr = normalizeApiError(504, {
      detail: { detail: "Timed out", code: "CHAT_TIMEOUT" },
    });
    expect(nestedErr.code).toBe("CHAT_TIMEOUT");
    expect(nestedErr.message).toBe("Timed out");

    const validationErr = normalizeApiError(422, {
      detail: [{ loc: ["body", "message"], msg: "Field required" }],
    });
    expect(validationErr.code).toBe("VALIDATION_ERROR");
    expect(validationErr.message).toContain("message: Field required");

    const authErr = normalizeApiError(401, null);
    expect(authErr.kind).toBe("unauthorized");

    const rateErr = normalizeApiError(429, null, new Headers({ "retry-after": "15" }));
    expect(rateErr.kind).toBe("rate_limited");
    expect(rateErr.retryAfterSeconds).toBe(15);
  });

  it("handles malformed non-JSON error responses safely without leaking internals", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response("<html>trace secret</html>", {
        status: 500,
        headers: { "Content-Type": "text/html" },
      }),
    );

    await expect(apiFetch("/api/orders")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      kind: "server",
    });
  });

  it("normalizes network drops and timeouts into ApiError", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(apiFetch("/api/chat")).rejects.toMatchObject({
      status: 0,
      kind: "network",
      code: "NETWORK_ERROR",
    });

    const timeoutErr = normalizeNetworkError(
      new DOMException("aborted", "TimeoutError"),
      "req-timeout",
    );
    expect(timeoutErr).toBeInstanceOf(ApiError);
    expect(timeoutErr.status).toBe(504);
    expect(timeoutErr.kind).toBe("timeout");
    expect(timeoutErr.code).toBe("REQUEST_TIMEOUT");
  });

  it("uses Render Free cold-start-tolerant default timeout with headroom over BFF", async () => {
    expect(DEFAULT_TIMEOUT_MS).toBe(50_000);
    const timeoutSpy = vi.spyOn(AbortSignal, "timeout");
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(mockJsonResponse({ ok: true }));
    await apiFetch("/api/restaurants");
    expect(timeoutSpy).toHaveBeenCalledWith(DEFAULT_TIMEOUT_MS);
  });
});
