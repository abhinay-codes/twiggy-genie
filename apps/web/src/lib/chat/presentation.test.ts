import { describe, expect, it } from "vitest";

import {
  CHAT_TAB_STORAGE_KEY,
  WORKFLOW_STATUS_META,
  clearChatTabSession,
  formatIntentLabel,
  isPotentialOrderMutationReply,
  selectRelevantTurnCards,
  splitAssistantTextForCards,
} from "./presentation";

const cancelledOrder = { id: "ord-cancel", status: "cancelled" };
const confirmedOrder = { id: "ord-ok", status: "confirmed" };
const preview = { preview_id: "prev-1", total_amount: 420, items: [] };
const restaurants = [
  { id: "R001", name: "Chaat Hub 1" },
  { id: "R002", name: "Spice Wok 2" },
];
const dishes = [{ id: "D001", name: "Paneer Tikka", restaurant_id: "R001" }];

const baseInput = {
  needsClarification: false,
  responseText: "OK",
  selectedRestaurant: restaurants[0] ?? null,
  restaurants,
  dishes,
  cart: { items: [{ dish_name: "Paneer Tikka", quantity: 1 }] },
  preview,
  order: cancelledOrder,
  pendingConfirmation: null,
};

describe("presentation helpers", () => {
  it("defines metadata for all 8 backend workflow statuses", () => {
    expect(Object.keys(WORKFLOW_STATUS_META).sort()).toEqual([
      "awaiting_cancel_confirm",
      "awaiting_clarification",
      "awaiting_high_value_confirm",
      "awaiting_order_confirm",
      "awaiting_reconciliation",
      "completed",
      "failed",
      "idle",
    ]);
  });

  it("formats known intent labels and returns null for unknown ones", () => {
    expect(formatIntentLabel("discover_restaurants")).toBe("Restaurants");
    expect(formatIntentLabel("browse_menu")).toBe("Menu");
    expect(formatIntentLabel("unknown_future_intent")).toBeNull();
    expect(formatIntentLabel(null)).toBeNull();
  });

  it("suppresses stale cancelled orders on unrelated and misclassified confirm_order turns", () => {
    for (const intent of [
      "discover_restaurants",
      "browse_menu",
      "dish_info",
      "view_cart",
      "add_to_cart",
      "checkout",
      "clarify",
      "general",
      "reject_confirmation",
    ]) {
      const selected = selectRelevantTurnCards({
        ...baseInput,
        intent,
        workflowStatus: "completed",
      });
      expect(selected.order).toBeNull();
    }

    const misclassified = selectRelevantTurnCards({
      ...baseInput,
      intent: "confirm_order",
      workflowStatus: "completed",
    });
    expect(misclassified.order).toBeNull();
    expect(misclassified.preview).toBeNull();
  });

  it("preserves confirmed orders on confirm_order and orders on track_order/cancel_order", () => {
    expect(
      selectRelevantTurnCards({
        ...baseInput,
        intent: "confirm_order",
        workflowStatus: "completed",
        order: confirmedOrder,
      }).order?.id,
    ).toBe("ord-ok");

    expect(
      selectRelevantTurnCards({
        ...baseInput,
        intent: "track_order",
        workflowStatus: "completed",
        order: cancelledOrder,
      }).order?.id,
    ).toBe("ord-cancel");

    expect(
      selectRelevantTurnCards({
        ...baseInput,
        intent: "cancel_order",
        workflowStatus: "completed",
        order: cancelledOrder,
      }).order?.id,
    ).toBe("ord-cancel");
  });

  it("detects mutation confirmation replies only when a confirmation gate is pending", () => {
    expect(isPotentialOrderMutationReply("Confirm", true)).toBe(true);
    expect(isPotentialOrderMutationReply("Confirm cancellation", true)).toBe(true);
    expect(isPotentialOrderMutationReply("Show my cart", true)).toBe(false);
    expect(isPotentialOrderMutationReply("Confirm", false)).toBe(false);
  });

  it("collapses verbatim bullet lines only when matching card data is displayed", () => {
    const raw =
      "Here are matching restaurants:\n- Chaat Hub 1 (R001)\n- Spice Wok 2 (R002)\n\nAsk me to show the menu.";
    const split = splitAssistantTextForCards(raw, { restaurantsShown: true });
    expect(split.hasCollapsedDetails).toBe(true);
    expect(split.summary).toContain("Ask me to show the menu.");
    expect(split.summary).not.toContain("- Chaat Hub 1");
    expect(split.fullText).toContain("- Chaat Hub 1");

    const tracking = "Order status: confirmed.\nTimeline:\n- confirmed: 2026-12-31T10:00:00Z";
    const keepTimeline = splitAssistantTextForCards(tracking, {
      orderShown: true,
      orderHasTimeline: false,
    });
    expect(keepTimeline.hasCollapsedDetails).toBe(false);
    expect(keepTimeline.summary).toContain("2026-12-31T10:00:00Z");
  });

  it("clears only tg_genie_chat_tab_v1 from sessionStorage", () => {
    window.sessionStorage.setItem(CHAT_TAB_STORAGE_KEY, '{"conversationId":null,"messages":[]}');
    window.sessionStorage.setItem("unrelated_key", "preserve");

    clearChatTabSession();

    expect(window.sessionStorage.getItem(CHAT_TAB_STORAGE_KEY)).toBeNull();
    expect(window.sessionStorage.getItem("unrelated_key")).toBe("preserve");
  });
});
