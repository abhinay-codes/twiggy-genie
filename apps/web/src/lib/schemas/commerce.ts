import { z } from "zod";

import { catalogIdSchema } from "@/lib/schemas/catalog";
import type { OrderStatus } from "@/types/api";

export const uuidParamSchema = z.string().uuid("Invalid identifier format.");

export const cartItemAddSchema = z
  .object({
    dish_id: catalogIdSchema,
    quantity: z
      .number({ invalid_type_error: "Quantity must be a number." })
      .int("Quantity must be a whole number.")
      .min(1, "Quantity must be at least 1.")
      .max(100, "Quantity cannot exceed 100."),
    expected_version: z.number().int().min(1).optional(),
  })
  .strict();

export const cartItemUpdateSchema = z
  .object({
    quantity: z
      .number({ invalid_type_error: "Quantity must be a number." })
      .int("Quantity must be a whole number.")
      .min(1, "Quantity must be at least 1.")
      .max(100, "Quantity cannot exceed 100."),
    expected_version: z.number().int().min(1).optional(),
  })
  .strict();

export const expectedVersionParamSchema = z.preprocess(
  (raw) => (raw === null || raw === undefined || raw === "" ? undefined : Number(raw)),
  z.number().int().min(1).optional(),
);

export const checkoutPreviewSchema = z
  .object({
    delivery_address: z
      .string()
      .trim()
      .max(500, "Delivery address must be 500 characters or fewer.")
      .nullable()
      .optional()
      .transform((val) => (val && val.length > 0 ? val : undefined)),
  })
  .strict();

export const orderPlaceSchema = z
  .object({
    preview_id: z.string().uuid("Invalid preview identifier."),
    confirmation_token: z.string().trim().min(1).max(256),
    high_value_confirmation_token: z
      .string()
      .trim()
      .min(1)
      .max(256)
      .nullable()
      .optional(),
  })
  .strict();

export const orderCancelSchema = z
  .object({
    reason: z
      .string()
      .trim()
      .max(500, "Reason must be 500 characters or fewer.")
      .nullable()
      .optional()
      .transform((val) => (val && val.length > 0 ? val : undefined)),
  })
  .strict();

export const orderListQuerySchema = z.object({
  limit: z.preprocess(
    (raw) => (raw === null || raw === undefined || raw === "" ? 20 : Number(raw)),
    z.number().int().min(1).max(100),
  ),
  offset: z.preprocess(
    (raw) => (raw === null || raw === undefined || raw === "" ? 0 : Number(raw)),
    z.number().int().min(0),
  ),
});

export const ORDER_STATUS_META: Record<
  OrderStatus,
  { label: string; tone: "herb" | "coral" | "saffron" | "berry" | "neutral" }
> = {
  confirmed: { label: "Confirmed", tone: "coral" },
  preparing: { label: "Preparing", tone: "saffron" },
  out_for_delivery: { label: "Out for delivery", tone: "coral" },
  delivered: { label: "Delivered", tone: "herb" },
  cancelled: { label: "Cancelled", tone: "berry" },
};

export type OrderPlacementErrorAction =
  | { kind: "unauthorized" }
  | { kind: "ambiguous"; message: string }
  | { kind: "stale_preview"; message: string }
  | { kind: "definitive"; message: string };

/**
 * Classify `POST /api/orders` failures without ever claiming success or failure
 * when a network drop, timeout, or 5xx error leaves the commit outcome unknown.
 */
export function classifyOrderPlacementError(err: unknown): OrderPlacementErrorAction {
  const ambiguousMessage =
    "We couldn't confirm whether your order was placed. Your order may have been created — please check Order History before trying again.";

  if (
    typeof err === "object" &&
    err !== null &&
    "status" in err &&
    typeof (err as { status: unknown }).status === "number"
  ) {
    const status = (err as { status: number }).status;
    const message =
      "message" in err && typeof (err as { message: unknown }).message === "string"
        ? (err as { message: string }).message
        : "";
    const kind =
      "kind" in err && typeof (err as { kind: unknown }).kind === "string"
        ? (err as { kind: string }).kind
        : "";

    if (status === 401) {
      return { kind: "unauthorized" };
    }
    if (
      status === 0 ||
      status >= 500 ||
      kind === "timeout" ||
      kind === "network" ||
      kind === "unavailable" ||
      kind === "server"
    ) {
      return { kind: "ambiguous", message: ambiguousMessage };
    }
    if (status === 409) {
      return {
        kind: "stale_preview",
        message: `${message || "This checkout preview is no longer valid."} Please generate a fresh checkout preview to review updated details.`,
      };
    }
    return {
      kind: "definitive",
      message: message || "Unable to place your order right now.",
    };
  }

  return { kind: "ambiguous", message: ambiguousMessage };
}
