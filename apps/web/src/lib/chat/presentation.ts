import type { BadgeTone } from "@/components/ui/badge";
import type {
  ChatCartCardData,
  ChatDishCardData,
  ChatOrderCardData,
  ChatPendingConfirmation,
  ChatPreviewCardData,
  ChatRestaurantCardData,
  ChatWorkflowStatus,
} from "@/lib/schemas/chat";

export interface WorkflowStatusMeta {
  label: string;
  tone: BadgeTone;
  hint: string;
}

/**
 * UI presentation metadata for all 8 backend `WorkflowStatus` literals
 * defined in `backend/app/agent/state.py`.
 */
export const WORKFLOW_STATUS_META: Record<ChatWorkflowStatus, WorkflowStatusMeta> = {
  idle: {
    label: "Ready",
    tone: "neutral",
    hint: "Ask about restaurants, menus, your cart, or an order.",
  },
  awaiting_clarification: {
    label: "Needs clarification",
    tone: "saffron",
    hint: "Reply below to continue this conversation.",
  },
  awaiting_order_confirm: {
    label: "Awaiting confirmation",
    tone: "coral",
    hint: "Checkout preview ready — no order has been placed yet.",
  },
  awaiting_high_value_confirm: {
    label: "High-value confirmation",
    tone: "coral",
    hint: "Total exceeds ₹2,000.00 — explicit confirmation required before placement.",
  },
  awaiting_reconciliation: {
    label: "Needs status check",
    tone: "saffron",
    hint: "The last order attempt outcome is uncertain. Check your orders before retrying.",
  },
  awaiting_cancel_confirm: {
    label: "Confirm cancellation",
    tone: "berry",
    hint: "Your order has not been cancelled yet. Choose an option below.",
  },
  completed: {
    label: "Ready",
    tone: "herb",
    hint: "",
  },
  failed: {
    label: "Action failed",
    tone: "berry",
    hint: "Try refining your message or use the direct pages below.",
  },
};

export function getWorkflowStatusMeta(
  status: string | undefined,
): WorkflowStatusMeta | null {
  if (!status) return null;
  if (status in WORKFLOW_STATUS_META) {
    return WORKFLOW_STATUS_META[status as ChatWorkflowStatus];
  }
  return null;
}

const INTENT_LABELS: Record<string, string> = {
  discover_restaurants: "Restaurants",
  browse_menu: "Menu",
  add_to_cart: "Cart update",
  view_cart: "Cart",
  checkout: "Checkout preview",
  confirm_order: "Order confirmation",
  reject_confirmation: "Preview cancelled",
  track_order: "Order tracking",
  cancel_order: "Order cancellation",
  clarify: "Clarification",
  general: "Assistant",
};

export function formatIntentLabel(intent: string | null | undefined): string | null {
  if (!intent) return null;
  return INTENT_LABELS[intent] ?? null;
}

export interface TurnCardSelection {
  selectedRestaurant: ChatRestaurantCardData | null;
  restaurants: ChatRestaurantCardData[];
  dishes: ChatDishCardData[];
  cart: ChatCartCardData | null;
  preview: ChatPreviewCardData | null;
  order: ChatOrderCardData | null;
  showCheckOrdersLink: boolean;
  showCartManageLink: boolean;
}

export interface TurnCardInput {
  intent: string | null | undefined;
  workflowStatus: string | undefined;
  needsClarification: boolean;
  responseText: string;
  selectedRestaurant: ChatRestaurantCardData | null;
  restaurants: ChatRestaurantCardData[];
  dishes: ChatDishCardData[];
  cart: ChatCartCardData | null;
  preview: ChatPreviewCardData | null;
  order: ChatOrderCardData | null;
  pendingConfirmation: ChatPendingConfirmation | null;
}

const REMOVE_ITEM_HINT_RE = /removing items from the cart isn't supported/i;
const MULTI_MATCH_RE = /which restaurant|multiple matches|which one/i;

/**
 * `POST /api/chat` returns cumulative `AgentState` snapshots on every turn.
 * Select only the structured cards relevant to the current turn so stale
 * cards from earlier turns are not repeatedly duplicated down the transcript.
 */
export function selectRelevantTurnCards(input: TurnCardInput): TurnCardSelection {
  const {
    intent,
    workflowStatus,
    needsClarification,
    responseText,
    selectedRestaurant,
    restaurants,
    dishes,
    cart,
    preview,
    order,
    pendingConfirmation,
  } = input;

  const empty: TurnCardSelection = {
    selectedRestaurant: null,
    restaurants: [],
    dishes: [],
    cart: null,
    preview: null,
    order: null,
    showCheckOrdersLink: workflowStatus === "awaiting_reconciliation",
    showCartManageLink: REMOVE_ITEM_HINT_RE.test(responseText),
  };

  if (workflowStatus === "awaiting_reconciliation") {
    return {
      ...empty,
      preview: preview ?? null,
      showCheckOrdersLink: true,
    };
  }

  if (needsClarification || workflowStatus === "awaiting_clarification") {
    // Only show candidate restaurants if the assistant is explicitly asking to pick among matches.
    const showCandidates =
      restaurants.length > 1 && MULTI_MATCH_RE.test(responseText);
    return {
      ...empty,
      restaurants: showCandidates ? restaurants : [],
    };
  }

  if (workflowStatus === "failed") {
    return empty;
  }

  switch (intent) {
    case "discover_restaurants":
      return {
        ...empty,
        restaurants,
        selectedRestaurant:
          restaurants.length === 1 ? (restaurants[0] ?? null) : null,
      };
    case "browse_menu":
      return {
        ...empty,
        selectedRestaurant,
        dishes,
      };
    case "view_cart":
    case "add_to_cart":
      return {
        ...empty,
        cart,
        showCartManageLink:
          empty.showCartManageLink || (cart !== null && cart.items.length > 0),
      };
    case "checkout":
      return {
        ...empty,
        // Never display an older placed order next to a new checkout preview.
        preview,
      };
    case "confirm_order": {
      const hasPlacedOrder =
        order !== null &&
        order.status !== "cancelled" &&
        (workflowStatus === "completed" ||
          pendingConfirmation === null ||
          pendingConfirmation.kind === "cancel_order");
      if (hasPlacedOrder) {
        return { ...empty, order };
      }
      // Only show preview if an order confirmation gate is actually active.
      if (
        workflowStatus === "awaiting_order_confirm" ||
        workflowStatus === "awaiting_high_value_confirm"
      ) {
        return { ...empty, preview };
      }
      return empty;
    }
    case "reject_confirmation":
      // If rejecting cancellation, keep the placed order visible if present.
      if (
        order !== null &&
        (order.status !== undefined && order.status !== "cancelled")
      ) {
        return { ...empty, order };
      }
      return empty;
    case "track_order":
      return {
        ...empty,
        order,
      };
    case "cancel_order":
      return {
        ...empty,
        order,
      };
    case "clarify":
    case "general":
      return empty;
    default: {
      // Safe fallback when backend omits intent (never mix preview + placed order).
      if (
        workflowStatus === "awaiting_order_confirm" ||
        workflowStatus === "awaiting_high_value_confirm"
      ) {
        return { ...empty, preview };
      }
      if (workflowStatus === "awaiting_cancel_confirm") {
        return { ...empty, order };
      }
      return empty;
    }
  }
}

export interface SplitAssistantOptions {
  restaurantsShown?: boolean;
  dishesShown?: boolean;
  cartShown?: boolean;
  previewShown?: boolean;
  orderShown?: boolean;
  orderHasItems?: boolean;
  orderHasBreakdown?: boolean;
  orderHasTimeline?: boolean;
}

export interface SplitAssistantText {
  summary: string;
  hasCollapsedDetails: boolean;
  fullText: string;
}

const BULLET_LINE_RE = /^-\s+/;
const SUBTOTAL_LINE_RE = /^Subtotal:/i;
const FEE_TAX_TOTAL_LINE_RE = /^(?:Delivery fee|Tax|Total):/i;
const ORDER_META_LINE_RE = /^(?:Order ID|Status):/i;
const TIMELINE_HEADER_RE = /^Timeline:$/i;

/**
 * Gently collapses verbatim structured bullet lines emitted by backend formatters
 * (`format_restaurant_response`, `format_menu_response`, `format_cart_response`,
 * `format_preview_response`, `format_order_confirmation`, `format_order_tracking`)
 * ONLY when the matching data is actually rendered in a structured card below.
 *
 * All prose explanations, warnings, budget notes, Jain/allergen notes, ETA notes,
 * expiry notices, and confirmation instructions remain directly visible, and the
 * full original text stays accessible via a toggle.
 */
export function splitAssistantTextForCards(
  rawText: string,
  options: SplitAssistantOptions,
): SplitAssistantText {
  const fullText = rawText.trim();
  const hasAnyCard = Boolean(
    options.restaurantsShown ||
      options.dishesShown ||
      options.cartShown ||
      options.previewShown ||
      options.orderShown,
  );
  if (!fullText || !hasAnyCard) {
    return { summary: fullText, hasCollapsedDetails: false, fullText };
  }

  const lines = fullText.split("\n");
  const canCollapseBullets = Boolean(
    options.restaurantsShown ||
      options.dishesShown ||
      options.cartShown ||
      options.previewShown ||
      (options.orderShown && (options.orderHasItems || options.orderHasTimeline)),
  );
  const canCollapseSubtotal = Boolean(
    options.cartShown ||
      options.previewShown ||
      (options.orderShown && options.orderHasBreakdown),
  );
  const canCollapseFeesAndTotal = Boolean(
    options.previewShown || (options.orderShown && options.orderHasBreakdown),
  );

  let collapsedCount = 0;
  let insideTimeline = false;
  const keptLines: string[] = [];

  for (const line of lines) {
    const trimmed = line.trim();
    if (TIMELINE_HEADER_RE.test(trimmed)) {
      if (options.orderShown && options.orderHasTimeline) {
        insideTimeline = true;
        collapsedCount += 1;
        continue;
      }
      keptLines.push(line);
      continue;
    }
    if (trimmed === "") {
      insideTimeline = false;
      keptLines.push(line);
      continue;
    }
    if (BULLET_LINE_RE.test(trimmed)) {
      if (insideTimeline && !options.orderHasTimeline) {
        keptLines.push(line);
        continue;
      }
      if (canCollapseBullets) {
        collapsedCount += 1;
        continue;
      }
    }
    if (canCollapseSubtotal && SUBTOTAL_LINE_RE.test(trimmed)) {
      collapsedCount += 1;
      continue;
    }
    if (canCollapseFeesAndTotal && FEE_TAX_TOTAL_LINE_RE.test(trimmed)) {
      collapsedCount += 1;
      continue;
    }
    if (options.orderShown && ORDER_META_LINE_RE.test(trimmed)) {
      collapsedCount += 1;
      continue;
    }
    keptLines.push(line);
  }

  if (collapsedCount === 0) {
    return { summary: fullText, hasCollapsedDetails: false, fullText };
  }

  const summary = keptLines
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  if (!summary) {
    return { summary: fullText, hasCollapsedDetails: false, fullText };
  }

  return {
    summary,
    hasCollapsedDetails: true,
    fullText,
  };
}

/**
 * Conservative check matching utterances that can mutate/confirm an order or
 * cancellation on the backend. Used strictly to avoid showing a blind "Retry"
 * button after ambiguous timeout/network failures — never used as an intent
 * classifier or consent check.
 */
const MUTATION_CONFIRMATION_RE =
  /^(?:yes|confirm|confirmed|go ahead|place\b|cancel\b|proceed\b)/i;

export function isPotentialOrderMutationReply(
  text: string,
  hasPendingConfirmation: boolean,
): boolean {
  if (!hasPendingConfirmation) return false;
  return MUTATION_CONFIRMATION_RE.test(text.trim());
}

/**
 * Format an ISO timestamp for secondary display only, falling back to the raw
 * backend string if parsing fails.
 */
export function formatOptionalTimestamp(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) return raw;
  return date.toLocaleString("en-IN", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatShortConversationId(id: string): string {
  return id.length > 8 ? id.slice(0, 8) : id;
}

/** Shared `sessionStorage` key holding ONLY active-tab display transcript metadata. */
export const CHAT_TAB_STORAGE_KEY = "tg_genie_chat_tab_v1";

/**
 * SSR-safe removal of ONLY the active-tab chat transcript entry.
 * Preserves all unrelated `sessionStorage` entries and ignores unavailable storage.
 */
export function clearChatTabSession(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(CHAT_TAB_STORAGE_KEY);
  } catch {
    // Ignore unavailable or restricted sessionStorage.
  }
}
