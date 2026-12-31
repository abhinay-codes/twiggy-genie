import { z } from "zod";

export const profileDietSchema = z.enum(["veg", "jain", "eggetarian", "nonveg"]);
export const tokenScopeSchema = z.enum(["api", "eval", "mcp"]);

/**
 * Internal server-side session payload sealed inside the encrypted HttpOnly cookie.
 * `accessToken` must NEVER be returned to browser JavaScript or logged.
 */
export const sessionPayloadSchema = z
  .object({
    accessToken: z.string().min(1),
    userId: z.string().uuid(),
    tokenScope: tokenScopeSchema,
    expiresAt: z.string().datetime({ offset: true }),
  })
  .strict();

export type SessionPayload = z.infer<typeof sessionPayloadSchema>;

/** Matches backend `HIGH_VALUE_THRESHOLD` (strictly greater than ₹2,000.00 requires HV confirmation). */
export const HIGH_VALUE_THRESHOLD_INR = 2000;

export const DIET_OPTIONS = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-veg" },
] as const;
