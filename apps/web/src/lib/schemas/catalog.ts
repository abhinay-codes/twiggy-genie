import { z } from "zod";

import { CANONICAL_ALLERGEN_CODES } from "@/lib/schemas/auth";
import type { ProfileResponse, VegType } from "@/types/api";

/** Safe identifier format matching backend `String(16)` restaurant/dish IDs (blocks path traversal). */
export const catalogIdSchema = z
  .string()
  .trim()
  .min(1, "Identifier is required.")
  .max(16, "Identifier is too long.")
  .regex(/^[A-Za-z0-9_-]+$/, "Invalid identifier format.");

export const restaurantSortBySchema = z.enum(["rating", "name", "price_band"]);
export const menuSortBySchema = z.enum([
  "rating",
  "price",
  "prep_minutes",
  "spice_level",
  "name",
]);
export const sortOrderSchema = z.enum(["asc", "desc"]);
export const vegTypeSchema = z.enum(["veg", "egg", "nonveg"]);

const allergenListSchema = z
  .array(
    z
      .string()
      .trim()
      .toLowerCase()
      .refine(
        (code) => (CANONICAL_ALLERGEN_CODES as readonly string[]).includes(code),
        "Unknown allergen code.",
      ),
  )
  .transform((codes) => [...new Set(codes)].sort());

function parseOptionalBool(raw: string | null): boolean | undefined {
  if (raw === null || raw === "") return undefined;
  if (raw === "true" || raw === "1") return true;
  if (raw === "false" || raw === "0") return false;
  return undefined;
}

function parseOptionalFiniteNumber(raw: string | null): number | undefined {
  if (raw === null || raw.trim() === "") return undefined;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

function parseAllergenParams(params: URLSearchParams): string[] {
  const values: string[] = [];
  for (const entry of params.getAll("exclude_allergen")) {
    for (const part of entry.split(",")) {
      const cleaned = part.trim().toLowerCase();
      if (cleaned) values.push(cleaned);
    }
  }
  return values;
}

export const restaurantQuerySchema = z.object({
  city: z.string().trim().max(80).optional(),
  cuisine: z.string().trim().max(80).optional(),
  is_open: z.boolean().optional(),
  min_rating: z.number().finite().min(0).max(5).optional(),
  price_band: z.number().int().min(1).max(4).optional(),
  q: z.string().trim().max(100).optional(),
  sort_by: restaurantSortBySchema.default("rating"),
  sort_order: sortOrderSchema.default("desc"),
  limit: z.number().int().min(1).max(100).default(12),
  offset: z.number().int().min(0).default(0),
});

export type RestaurantQuery = z.infer<typeof restaurantQuerySchema>;

export const menuQuerySchema = z
  .object({
    veg_type: vegTypeSchema.optional(),
    jain_friendly: z.boolean().optional(),
    min_spice: z.number().int().min(0).max(5).optional(),
    max_spice: z.number().int().min(0).max(5).optional(),
    exclude_allergen: allergenListSchema.default([]),
    min_price: z.number().finite().gt(0).optional(),
    max_price: z.number().finite().gt(0).optional(),
    q: z.string().trim().max(100).optional(),
    sort_by: menuSortBySchema.default("rating"),
    sort_order: sortOrderSchema.default("desc"),
    limit: z.number().int().min(1).max(100).default(20),
    offset: z.number().int().min(0).default(0),
  })
  .refine(
    (q) =>
      q.min_spice === undefined ||
      q.max_spice === undefined ||
      q.min_spice <= q.max_spice,
    { message: "Minimum spice cannot exceed maximum spice.", path: ["min_spice"] },
  )
  .refine(
    (q) =>
      q.min_price === undefined ||
      q.max_price === undefined ||
      q.min_price <= q.max_price,
    { message: "Minimum price cannot exceed maximum price.", path: ["min_price"] },
  );

export type MenuQuery = z.infer<typeof menuQuerySchema>;

export function parseRestaurantQueryParams(params: URLSearchParams) {
  return restaurantQuerySchema.safeParse({
    city: params.get("city")?.trim() || undefined,
    cuisine: params.get("cuisine")?.trim() || undefined,
    is_open: parseOptionalBool(params.get("is_open")),
    min_rating: parseOptionalFiniteNumber(params.get("min_rating")),
    price_band: parseOptionalFiniteNumber(params.get("price_band")),
    q: params.get("q")?.trim() || undefined,
    sort_by: params.get("sort_by") || undefined,
    sort_order: params.get("sort_order") || undefined,
    limit: parseOptionalFiniteNumber(params.get("limit")),
    offset: parseOptionalFiniteNumber(params.get("offset")),
  });
}

export function parseMenuQueryParams(params: URLSearchParams) {
  return menuQuerySchema.safeParse({
    veg_type: params.get("veg_type") || undefined,
    jain_friendly: parseOptionalBool(params.get("jain_friendly")),
    min_spice: parseOptionalFiniteNumber(params.get("min_spice")),
    max_spice: parseOptionalFiniteNumber(params.get("max_spice")),
    exclude_allergen: parseAllergenParams(params),
    min_price: parseOptionalFiniteNumber(params.get("min_price")),
    max_price: parseOptionalFiniteNumber(params.get("max_price")),
    q: params.get("q")?.trim() || undefined,
    sort_by: params.get("sort_by") || undefined,
    sort_order: params.get("sort_order") || undefined,
    limit: parseOptionalFiniteNumber(params.get("limit")),
    offset: parseOptionalFiniteNumber(params.get("offset")),
  });
}

export function buildRestaurantQueryString(query: Partial<RestaurantQuery>): string {
  const sp = new URLSearchParams();
  if (query.city) sp.set("city", query.city);
  if (query.cuisine) sp.set("cuisine", query.cuisine);
  if (query.is_open !== undefined) sp.set("is_open", String(query.is_open));
  if (query.min_rating !== undefined) sp.set("min_rating", String(query.min_rating));
  if (query.price_band !== undefined) sp.set("price_band", String(query.price_band));
  if (query.q) sp.set("q", query.q);
  if (query.sort_by) sp.set("sort_by", query.sort_by);
  if (query.sort_order) sp.set("sort_order", query.sort_order);
  if (query.limit !== undefined) sp.set("limit", String(query.limit));
  if (query.offset !== undefined && query.offset > 0) sp.set("offset", String(query.offset));
  return sp.toString();
}

export function buildMenuQueryString(query: Partial<MenuQuery>): string {
  const sp = new URLSearchParams();
  if (query.veg_type) sp.set("veg_type", query.veg_type);
  if (query.jain_friendly !== undefined) sp.set("jain_friendly", String(query.jain_friendly));
  if (query.min_spice !== undefined) sp.set("min_spice", String(query.min_spice));
  if (query.max_spice !== undefined) sp.set("max_spice", String(query.max_spice));
  if (query.exclude_allergen && query.exclude_allergen.length > 0) {
    for (const code of [...new Set(query.exclude_allergen)].sort()) {
      sp.append("exclude_allergen", code);
    }
  }
  if (query.min_price !== undefined) sp.set("min_price", String(query.min_price));
  if (query.max_price !== undefined) sp.set("max_price", String(query.max_price));
  if (query.q) sp.set("q", query.q);
  if (query.sort_by) sp.set("sort_by", query.sort_by);
  if (query.sort_order) sp.set("sort_order", query.sort_order);
  if (query.limit !== undefined) sp.set("limit", String(query.limit));
  if (query.offset !== undefined && query.offset > 0) sp.set("offset", String(query.offset));
  return sp.toString();
}

export interface ProfileMenuDefaults {
  veg_type?: VegType;
  jain_friendly?: boolean;
  exclude_allergen: string[];
  notice?: string;
}

/**
 * Derive initial menu browsing defaults from a signed-in user's saved profile.
 * Never modifies the saved profile and accurately discloses the `eggetarian` limit
 * (menu API accepts a single `veg_type` value at a time).
 */
export function deriveMenuDefaultsFromProfile(
  profile: ProfileResponse | null,
): ProfileMenuDefaults {
  if (!profile) {
    return { exclude_allergen: [] };
  }
  const allergens = [...profile.allergens].sort();
  if (profile.diet === "veg") {
    return { veg_type: "veg", exclude_allergen: allergens };
  }
  if (profile.diet === "jain") {
    return { veg_type: "veg", jain_friendly: true, exclude_allergen: allergens };
  }
  if (profile.diet === "eggetarian") {
    return {
      exclude_allergen: allergens,
      notice:
        "Your profile is Eggetarian. Showing all categories because the menu API filters by a single veg_type (veg, egg, or nonveg) at a time; your allergen exclusions are still pre-applied.",
    };
  }
  return { exclude_allergen: allergens };
}

export function formatPriceBand(band: number): string {
  return "₹".repeat(Math.min(4, Math.max(1, band)));
}

export const SPICE_LABELS: Record<number, string> = {
  0: "None",
  1: "Mild",
  2: "Gentle",
  3: "Medium",
  4: "Spicy",
  5: "Fiery",
};

export const VEG_TYPE_META: Record<
  VegType,
  { label: string; tone: "herb" | "saffron" | "berry" }
> = {
  veg: { label: "Veg", tone: "herb" },
  egg: { label: "Egg", tone: "saffron" },
  nonveg: { label: "Non-veg", tone: "berry" },
};
