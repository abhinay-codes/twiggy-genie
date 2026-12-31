import { describe, expect, it } from "vitest";

import { sanitizeRedirectPath } from "./auth";
import {
  CHAT_MESSAGE_MAX_LENGTH,
  chatRequestSchema,
  narrowChatOrder,
  sanitizeChatResponse,
} from "./chat";
import {
  cartItemAddSchema,
  checkoutPreviewSchema,
  classifyOrderPlacementError,
  orderPlaceSchema,
  uuidParamSchema,
} from "./commerce";

describe("chatRequestSchema", () => {
  it("accepts a trimmed message and optional valid UUID conversation_id", () => {
    const id = "11111111-1111-4111-8111-111111111111";
    const parsed = chatRequestSchema.safeParse({
      message: "  Find veg restaurants  ",
      conversation_id: id,
    });
    expect(parsed.success).toBe(true);
    if (parsed.success) {
      expect(parsed.data).toEqual({
        message: "Find veg restaurants",
        conversation_id: id,
      });
    }
  });

  it("rejects blank messages, oversized messages, invalid UUIDs, and unexpected fields", () => {
    expect(chatRequestSchema.safeParse({ message: "   " }).success).toBe(false);
    expect(
      chatRequestSchema.safeParse({
        message: "a".repeat(CHAT_MESSAGE_MAX_LENGTH + 1),
      }).success,
    ).toBe(false);
    expect(
      chatRequestSchema.safeParse({
        message: "hi",
        conversation_id: "not-a-uuid",
      }).success,
    ).toBe(false);
    expect(
      chatRequestSchema.safeParse({
        message: "hi",
        user_id: "11111111-1111-4111-8111-111111111111",
      }).success,
    ).toBe(false);
  });
});

describe("sanitizeChatResponse", () => {
  it("strips forbidden secret keys recursively while preserving contract fields", () => {
    const result = sanitizeChatResponse({
      conversation_id: "22222222-2222-4222-8222-222222222222",
      response: "Preview ready",
      workflow_status: "awaiting_order_confirm",
      intent: "checkout",
      access_token: "secret-bearer",
      checkout_preview: {
        preview_id: "p1",
        total_amount: 450,
        confirmation_token: "secret-confirm",
        high_value_confirmation_token: "secret-hv",
      },
      restaurants: [],
      dishes: [],
    });
    expect(result).not.toBeNull();
    expect(result).not.toHaveProperty("access_token");
    expect(result?.checkout_preview).toEqual({
      preview_id: "p1",
      total_amount: 450,
    });
  });

  it("returns null for malformed envelopes", () => {
    expect(sanitizeChatResponse({ conversation_id: "bad", response: 123 })).toBeNull();
    expect(sanitizeChatResponse(null)).toBeNull();
  });

  it("narrows order snapshots including optional breakdown and timeline", () => {
    const order = narrowChatOrder({
      id: "ord-1",
      status: "confirmed",
      subtotal: 200,
      delivery_fee: 30,
      tax_amount: 10,
      total_amount: 240,
      high_value_confirmed: false,
      timeline: [{ status: "confirmed", reached: true, timestamp: "2026-12-31T10:00:00Z" }],
    });
    expect(order?.subtotal).toBe(200);
    expect(order?.timeline).toHaveLength(1);
  });
});

describe("commerce schemas & redirect sanitizer", () => {
  it("validates cart additions, checkout previews, and order placement strictly", () => {
    expect(cartItemAddSchema.safeParse({ dish_id: "D0001", quantity: 1 }).success).toBe(true);
    expect(cartItemAddSchema.safeParse({ dish_id: "D0001", quantity: 101 }).success).toBe(false);
    expect(cartItemAddSchema.safeParse({ dish_id: "D0001", quantity: 1, price: 1 }).success).toBe(
      false,
    );
    expect(checkoutPreviewSchema.safeParse({ delivery_address: "  " }).success).toBe(true);
    expect(
      orderPlaceSchema.safeParse({
        preview_id: "33333333-3333-4333-8333-333333333333",
        confirmation_token: "tok",
        user_confirmed: true,
      }).success,
    ).toBe(false);
    expect(uuidParamSchema.safeParse("33333333-3333-4333-8333-333333333333").success).toBe(true);
    expect(uuidParamSchema.safeParse("../admin").success).toBe(false);
  });

  it("blocks open redirects in sanitizeRedirectPath", () => {
    expect(sanitizeRedirectPath("/orders")).toBe("/orders");
    expect(sanitizeRedirectPath("//evil.example")).toBe("/profile");
    expect(sanitizeRedirectPath("/\\evil.example")).toBe("/profile");
    expect(sanitizeRedirectPath("https://evil.example")).toBe("/profile");
  });
});

describe("classifyOrderPlacementError", () => {
  it("treats network, timeout, 5xx, and unknown errors as ambiguous", () => {
    expect(classifyOrderPlacementError({ status: 0, kind: "network", message: "offline" }).kind).toBe(
      "ambiguous",
    );
    expect(classifyOrderPlacementError({ status: 504, kind: "timeout", message: "timeout" }).kind).toBe(
      "ambiguous",
    );
    expect(classifyOrderPlacementError({ status: 502, kind: "server", message: "bad gw" }).kind).toBe(
      "ambiguous",
    );
    expect(
      classifyOrderPlacementError({ status: 503, kind: "unavailable", message: "down" }).kind,
    ).toBe("ambiguous");
    expect(classifyOrderPlacementError(new Error("boom")).kind).toBe("ambiguous");
  });

  it("preserves unauthorized, stale preview (409), and definitive errors", () => {
    expect(classifyOrderPlacementError({ status: 401, kind: "unauthorized", message: "exp" }).kind).toBe(
      "unauthorized",
    );
    const stale = classifyOrderPlacementError({
      status: 409,
      kind: "conflict",
      message: "Price drifted.",
    });
    expect(stale.kind).toBe("stale_preview");
    if (stale.kind === "stale_preview") {
      expect(stale.message).toContain("fresh checkout preview");
    }
    expect(classifyOrderPlacementError({ status: 400, kind: "validation", message: "bad" }).kind).toBe(
      "definitive",
    );
    expect(classifyOrderPlacementError({ status: 422, kind: "validation", message: "bad" }).kind).toBe(
      "definitive",
    );
  });
});
