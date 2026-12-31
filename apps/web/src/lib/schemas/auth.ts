import { z } from "zod";

import { profileDietSchema } from "./session";

export const MIN_PASSWORD_LENGTH = 8;
export const MAX_PASSWORD_LENGTH = 128;

/**
 * Exact 7 canonical allergen codes enforced by the backend `allergens` table
 * (verified from docs/DATASET_ANALYSIS.md and backend seed pipeline).
 */
export const CANONICAL_ALLERGENS = [
  { code: "dairy", label: "Dairy" },
  { code: "egg", label: "Egg" },
  { code: "gluten", label: "Gluten" },
  { code: "peanut", label: "Peanut" },
  { code: "shellfish", label: "Shellfish" },
  { code: "soy", label: "Soy" },
  { code: "tree_nut", label: "Tree nut" },
] as const;

export const CANONICAL_ALLERGEN_CODES = CANONICAL_ALLERGENS.map((a) => a.code);

const allergenCodeSchema = z
  .string()
  .trim()
  .toLowerCase()
  .refine(
    (val) => (CANONICAL_ALLERGEN_CODES as readonly string[]).includes(val),
    "Unsupported allergen code.",
  );

const emailSchema = z
  .string()
  .trim()
  .toLowerCase()
  .min(3, "Enter a valid email address.")
  .max(255, "Email must be 255 characters or fewer.")
  .refine(
    (val) => val.includes("@") && !val.startsWith("@") && !val.endsWith("@") && !val.includes(" "),
    "Enter a valid email address.",
  );

const citySchema = z
  .string()
  .trim()
  .min(1, "City is required.")
  .max(80, "City must be 80 characters or fewer.");

const optionalAddressSchema = z
  .string()
  .trim()
  .max(500, "Delivery address must be 500 characters or fewer.")
  .nullable()
  .optional()
  .transform((val) => (val && val.length > 0 ? val : null));

const budgetSchema = z
  .number({ invalid_type_error: "Budget must be a number." })
  .finite("Budget must be a finite number.")
  .gt(0, "Budget must be greater than 0.")
  .max(99_999_999.99, "Budget is too large.")
  .nullable()
  .optional()
  .transform((val) => (val === undefined ? null : val));

const latSchema = z
  .number({ invalid_type_error: "Latitude must be a number." })
  .finite("Latitude must be a finite number.")
  .min(-90, "Latitude must be between -90 and 90.")
  .max(90, "Latitude must be between -90 and 90.")
  .nullable()
  .optional()
  .transform((val) => (val === undefined ? null : val));

const lngSchema = z
  .number({ invalid_type_error: "Longitude must be a number." })
  .finite("Longitude must be a finite number.")
  .min(-180, "Longitude must be between -180 and 180.")
  .max(180, "Longitude must be between -180 and 180.")
  .nullable()
  .optional()
  .transform((val) => (val === undefined ? null : val));

function hasValidCoordPair(data: {
  delivery_lat?: number | null;
  delivery_lng?: number | null;
}): boolean {
  const hasLat = data.delivery_lat !== null && data.delivery_lat !== undefined;
  const hasLng = data.delivery_lng !== null && data.delivery_lng !== undefined;
  return hasLat === hasLng;
}

export const loginSchema = z
  .object({
    email: emailSchema,
    password: z
      .string()
      .min(1, "Password is required.")
      .max(MAX_PASSWORD_LENGTH, `Password must be ${MAX_PASSWORD_LENGTH} characters or fewer.`),
  })
  .strict();

export type LoginInput = z.infer<typeof loginSchema>;

export const registerSchema = z
  .object({
    email: emailSchema,
    password: z
      .string()
      .min(MIN_PASSWORD_LENGTH, `Password must be at least ${MIN_PASSWORD_LENGTH} characters.`)
      .max(MAX_PASSWORD_LENGTH, `Password must be ${MAX_PASSWORD_LENGTH} characters or fewer.`)
      .refine((v) => !v.includes("\0") && v.trim().length > 0, "Password is invalid."),
    city: citySchema,
    diet: profileDietSchema.default("nonveg"),
    allergens: z.array(allergenCodeSchema).default([]),
    budget: budgetSchema,
    delivery_address: optionalAddressSchema,
    delivery_lat: latSchema,
    delivery_lng: lngSchema,
  })
  .strict()
  .refine(hasValidCoordPair, {
    message: "Latitude and longitude must both be provided or both left empty.",
    path: ["delivery_lat"],
  });

export type RegisterInput = z.infer<typeof registerSchema>;

export const profileUpdateSchema = z
  .object({
    diet: profileDietSchema,
    allergens: z.array(allergenCodeSchema).default([]),
    city: citySchema,
    budget: budgetSchema,
    delivery_address: optionalAddressSchema,
    delivery_lat: latSchema,
    delivery_lng: lngSchema,
  })
  .strict()
  .refine(hasValidCoordPair, {
    message: "Latitude and longitude must both be provided or both left empty.",
    path: ["delivery_lat"],
  });

export type ProfileUpdateInput = z.infer<typeof profileUpdateSchema>;

export const changePasswordSchema = z
  .object({
    current_password: z
      .string()
      .min(1, "Current password is required.")
      .max(MAX_PASSWORD_LENGTH, `Password must be ${MAX_PASSWORD_LENGTH} characters or fewer.`),
    new_password: z
      .string()
      .min(MIN_PASSWORD_LENGTH, `New password must be at least ${MIN_PASSWORD_LENGTH} characters.`)
      .max(MAX_PASSWORD_LENGTH, `New password must be ${MAX_PASSWORD_LENGTH} characters or fewer.`)
      .refine((v) => !v.includes("\0") && v.trim().length > 0, "New password is invalid."),
  })
  .strict()
  .refine((d) => d.new_password !== d.current_password, {
    message: "New password must differ from current password.",
    path: ["new_password"],
  });

export type ChangePasswordInput = z.infer<typeof changePasswordSchema>;

/** Allow only safe same-origin relative redirect targets (blocks open redirects). */
export function sanitizeRedirectPath(raw: string | null | undefined, fallback = "/profile"): string {
  if (!raw) return fallback;
  const trimmed = raw.trim();
  if (
    !trimmed.startsWith("/") ||
    trimmed.startsWith("//") ||
    trimmed.includes("\\") ||
    /[\u0000-\u001f\u007f]/.test(trimmed)
  ) {
    return fallback;
  }
  return trimmed;
}

/** Parse an optional numeric text input safely (`""` -> `null`, non-numeric -> `NaN` for Zod error). */
export function parseOptionalNumberInput(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const num = Number(trimmed);
  return Number.isFinite(num) ? num : Number.NaN;
}
