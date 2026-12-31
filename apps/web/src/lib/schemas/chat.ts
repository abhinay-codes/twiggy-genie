import { z } from "zod";

import type { ChatResponse } from "@/types/api";

export const CHAT_MESSAGE_MAX_LENGTH = 2000;
export const CHAT_BFF_TIMEOUT_MS = 60_000;

/** Matches backend `WorkflowStatus` literals in `backend/app/agent/state.py`. */
export const workflowStatusSchema = z.enum([
  "idle",
  "awaiting_clarification",
  "awaiting_order_confirm",
  "awaiting_high_value_confirm",
  "awaiting_reconciliation",
  "awaiting_cancel_confirm",
  "completed",
  "failed",
]);

export type ChatWorkflowStatus = z.infer<typeof workflowStatusSchema>;

/** Matches backend `ChatRequest` (`extra="forbid"`): never accepts `user_id` or tokens. */
export const chatRequestSchema = z
  .object({
    message: z
      .string({ invalid_type_error: "Message must be a string." })
      .trim()
      .min(1, "Please enter a message.")
      .max(
        CHAT_MESSAGE_MAX_LENGTH,
        `Message must be ${CHAT_MESSAGE_MAX_LENGTH} characters or fewer.`,
      ),
    conversation_id: z
      .string()
      .uuid("Conversation ID must be a valid UUID.")
      .optional(),
  })
  .strict();

export type ChatRequestInput = z.infer<typeof chatRequestSchema>;

/** Matches backend `PendingConfirmation` TypedDict in `backend/app/agent/state.py`. */
export const pendingConfirmationSchema = z.object({
  kind: z.enum(["normal_order", "high_value_order", "cancel_order"]),
  preview_id: z.string().nullable().optional(),
  order_id: z.string().nullable().optional(),
  total_amount: z.number().finite().nullable().optional(),
  expires_at: z.string().nullable().optional(),
});

export type ChatPendingConfirmation = z.infer<typeof pendingConfirmationSchema>;

/** Defensive narrowing schemas for untyped nested `dict[str, Any]` fields in `ChatResponse`. */
export const chatRestaurantItemSchema = z.object({
  id: z.string(),
  name: z.string(),
  city: z.string().optional(),
  cuisine: z.string().optional(),
  rating: z.number().finite().optional(),
  price_band: z.number().int().min(1).max(4).optional(),
  is_open: z.boolean().optional(),
  open_hours: z.string().optional(),
});

export type ChatRestaurantCardData = z.infer<typeof chatRestaurantItemSchema>;

export const chatDishItemSchema = z.object({
  id: z.string(),
  restaurant_id: z.string().optional(),
  name: z.string(),
  veg_type: z.enum(["veg", "egg", "nonveg"]).optional(),
  jain_friendly: z.boolean().optional(),
  spice_level: z.number().int().min(0).max(5).optional(),
  allergens: z.array(z.string()).optional(),
  price: z.number().finite().optional(),
  prep_minutes: z.number().int().positive().optional(),
  rating: z.number().finite().optional(),
});

export type ChatDishCardData = z.infer<typeof chatDishItemSchema>;

export const chatLineItemSchema = z.object({
  dish_id: z.string().nullable().optional(),
  dish_name: z.string(),
  quantity: z.number().int().positive(),
  unit_price: z.number().finite().optional(),
  line_total: z.number().finite().optional(),
  veg_type: z.string().optional(),
  jain_friendly: z.boolean().optional(),
  allergens: z.array(z.string()).optional(),
});

export const chatCartSnapshotSchema = z.object({
  id: z.string().nullable().optional(),
  restaurant_id: z.string().nullable().optional(),
  restaurant_name: z.string().nullable().optional(),
  version: z.number().int().nonnegative().optional(),
  items: z.array(chatLineItemSchema).default([]),
  subtotal: z.number().finite().optional(),
  exceeds_budget: z.boolean().optional(),
  budget_remaining: z.number().finite().nullable().optional(),
  currency: z.string().optional(),
});

export type ChatCartCardData = z.infer<typeof chatCartSnapshotSchema>;

export const chatCheckoutPreviewSchema = z.object({
  preview_id: z.string().optional(),
  restaurant_id: z.string().optional(),
  restaurant_name: z.string().optional(),
  items: z.array(chatLineItemSchema).default([]),
  subtotal: z.number().finite().optional(),
  delivery_fee: z.number().finite().optional(),
  tax_amount: z.number().finite().optional(),
  total_amount: z.number().finite().optional(),
  exceeds_budget: z.boolean().optional(),
  budget_remaining: z.number().finite().nullable().optional(),
  currency: z.string().optional(),
  eta_minutes: z.number().int().positive().optional(),
  eta_source: z.string().optional(),
  delivery_address: z.string().nullable().optional(),
  requires_high_value_confirm: z.boolean().optional(),
  confirmation_message: z.string().nullable().optional(),
  expires_at: z.string().nullable().optional(),
});

export type ChatPreviewCardData = z.infer<typeof chatCheckoutPreviewSchema>;

export const chatOrderTimelineStepSchema = z.object({
  status: z.string(),
  label: z.string().optional(),
  reached: z.boolean().optional(),
  current: z.boolean().optional(),
  timestamp: z.string().nullable().optional(),
});

export const chatOrderSnapshotSchema = z.object({
  id: z.string().optional(),
  order_id: z.string().optional(),
  restaurant_id: z.string().optional(),
  restaurant_name: z.string().optional(),
  status: z.string().optional(),
  items: z.array(chatLineItemSchema).optional(),
  subtotal: z.number().finite().optional(),
  delivery_fee: z.number().finite().optional(),
  tax_amount: z.number().finite().optional(),
  total_amount: z.number().finite().optional(),
  eta_minutes: z.number().int().positive().optional(),
  currency: z.string().optional(),
  delivery_address: z.string().nullable().optional(),
  high_value_confirmed: z.boolean().optional(),
  can_cancel: z.boolean().optional(),
  cancelled_at: z.string().nullable().optional(),
  cancellation_reason: z.string().nullable().optional(),
  timeline: z.array(chatOrderTimelineStepSchema).optional(),
});

export type ChatOrderCardData = z.infer<typeof chatOrderSnapshotSchema>;

/** Secret keys that must never pass through the BFF or appear in UI state (defense-in-depth). */
const FORBIDDEN_CHAT_KEYS = new Set([
  "access_token",
  "bearer_token",
  "authorization",
  "confirmation_token",
  "high_value_confirmation_token",
  "encrypted_confirmation_token",
  "encrypted_high_value_confirmation_token",
  "password",
  "password_hash",
  "token_hash",
]);

function stripForbiddenKeys(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(stripForbiddenKeys);
  }
  if (value !== null && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      if (FORBIDDEN_CHAT_KEYS.has(k.toLowerCase())) {
        continue;
      }
      out[k] = stripForbiddenKeys(v);
    }
    return out;
  }
  return value;
}

export const chatResponseEnvelopeSchema = z.object({
  conversation_id: z.string().uuid(),
  response: z.string(),
  workflow_status: z.string(),
  intent: z.string().nullable().optional().transform((v) => v ?? null),
  needs_clarification: z.boolean().optional().default(false),
  selected_restaurant: z.record(z.unknown()).nullable().optional().transform((v) => v ?? null),
  restaurants: z.array(z.record(z.unknown())).optional().default([]),
  dishes: z.array(z.record(z.unknown())).optional().default([]),
  cart: z.record(z.unknown()).nullable().optional().transform((v) => v ?? null),
  checkout_preview: z.record(z.unknown()).nullable().optional().transform((v) => v ?? null),
  pending_confirmation: z.record(z.unknown()).nullable().optional().transform((v) => v ?? null),
  order: z.record(z.unknown()).nullable().optional().transform((v) => v ?? null),
});

/**
 * Defensively sanitize and validate a `ChatResponse` envelope returned by FastAPI.
 * Strips any unexpected forbidden secret keys and preserves the exact backend contract.
 */
export function sanitizeChatResponse(raw: unknown): ChatResponse | null {
  const cleaned = stripForbiddenKeys(raw);
  const parsed = chatResponseEnvelopeSchema.safeParse(cleaned);
  return parsed.success ? parsed.data : null;
}

export function narrowChatPendingConfirmation(
  raw: Record<string, unknown> | null | undefined,
): ChatPendingConfirmation | null {
  if (!raw) return null;
  const parsed = pendingConfirmationSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

export function narrowChatRestaurant(
  raw: Record<string, unknown> | null | undefined,
): ChatRestaurantCardData | null {
  if (!raw) return null;
  const parsed = chatRestaurantItemSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

export function narrowChatRestaurants(
  rows: Record<string, unknown>[] | undefined,
): ChatRestaurantCardData[] {
  if (!rows) return [];
  return rows.flatMap((row) => {
    const parsed = chatRestaurantItemSchema.safeParse(row);
    return parsed.success ? [parsed.data] : [];
  });
}

export function narrowChatDishes(
  rows: Record<string, unknown>[] | undefined,
): ChatDishCardData[] {
  if (!rows) return [];
  return rows.flatMap((row) => {
    const parsed = chatDishItemSchema.safeParse(row);
    return parsed.success ? [parsed.data] : [];
  });
}

export function narrowChatCart(
  raw: Record<string, unknown> | null | undefined,
): ChatCartCardData | null {
  if (!raw) return null;
  const parsed = chatCartSnapshotSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

export function narrowChatPreview(
  raw: Record<string, unknown> | null | undefined,
): ChatPreviewCardData | null {
  if (!raw) return null;
  const parsed = chatCheckoutPreviewSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

export function narrowChatOrder(
  raw: Record<string, unknown> | null | undefined,
): ChatOrderCardData | null {
  if (!raw) return null;
  const parsed = chatOrderSnapshotSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}
