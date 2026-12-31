/**
 * Exact TypeScript DTOs mirroring Twiggy Genie's frozen FastAPI Pydantic schemas.
 * Do not add invented fields or endpoints here.
 */

export type ProfileDiet = "veg" | "jain" | "eggetarian" | "nonveg";
export type VegType = "veg" | "egg" | "nonveg";
export type TokenScope = "api" | "eval" | "mcp";
export type OrderStatus =
  | "confirmed"
  | "preparing"
  | "out_for_delivery"
  | "delivered"
  | "cancelled";

export interface HealthResponse {
  status: string;
  service: string;
  environment: string;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: "bearer";
  user_id: string;
  token_scope: "api";
  expires_at: string;
}

export interface TokenRevokeResponse {
  status: "revoked";
  token_id: string;
  revoked_at: string;
}

export interface LogoutAllResponse {
  status: "revoked";
  revoked_count: number;
}

export interface ChangePasswordResponse {
  status: "password_changed";
  revoked_other_tokens: number;
}

export interface ProfileResponse {
  user_id: string;
  email: string | null;
  diet: ProfileDiet;
  jain_required: boolean;
  allergens: string[];
  city: string;
  budget: number | null;
  delivery_address: string | null;
  delivery_lat: number | null;
  delivery_lng: number | null;
  updated_at: string;
}

export interface RestaurantSummary {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  lat: number;
  lng: number;
  rating: number;
  open_time: string;
  close_time: string;
  open_hours: string;
  is_open: boolean;
  price_band: 1 | 2 | 3 | 4;
}

export interface RestaurantDetail extends RestaurantSummary {
  /** Untrusted external catalog text — always render as plain text only. */
  description: string;
  dish_count: number;
}

export interface RestaurantListResponse {
  items: RestaurantSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface DishItem {
  id: string;
  restaurant_id: string;
  name: string;
  veg_type: VegType;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
}

export interface DishDetail extends DishItem {
  restaurant_name: string;
  restaurant_city: string;
  restaurant_is_open: boolean;
}

export interface MenuListResponse {
  restaurant_id: string;
  items: DishItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface CartItemResponse {
  id: string;
  dish_id: string;
  dish_name: string;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface CartResponse {
  id: string | null;
  restaurant_id: string | null;
  restaurant_name: string | null;
  restaurant_is_open: boolean | null;
  status: "active";
  version: number;
  items: CartItemResponse[];
  subtotal: number;
  exceeds_budget: boolean;
  budget_remaining: number | null;
  currency: "INR";
  updated_at: string | null;
}

export interface OrderItemSnapshotResponse {
  dish_id: string | null;
  dish_name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
}

export interface CheckoutPreviewResponse {
  preview_id: string;
  confirmation_token: string;
  cart_id: string;
  cart_version: number;
  restaurant_id: string;
  restaurant_name: string;
  items: OrderItemSnapshotResponse[];
  subtotal: number;
  delivery_fee: number;
  tax_amount: number;
  total_amount: number;
  exceeds_budget: boolean;
  budget_remaining: number | null;
  currency: "INR";
  eta_minutes: number;
  eta_source: "haversine" | "default_travel_time";
  delivery_address: string | null;
  requires_high_value_confirm: boolean;
  high_value_confirmation_token: string | null;
  confirmation_message: string | null;
  expires_at: string;
  created_at: string;
}

export interface OrderResponse {
  id: string;
  preview_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: OrderStatus;
  items: OrderItemSnapshotResponse[];
  subtotal: number;
  delivery_fee: number;
  tax_amount: number;
  total_amount: number;
  currency: "INR";
  delivery_address: string | null;
  eta_minutes: number;
  high_value_confirmed: boolean;
  high_value_confirmed_at: string | null;
  preparing_at: string | null;
  out_for_delivery_at: string | null;
  delivered_at: string | null;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface OrderListResponse {
  items: OrderResponse[];
  total: number;
  limit: number;
  offset: number;
}

export interface OrderTimelineStep {
  status: OrderStatus;
  label: string;
  reached: boolean;
  current: boolean;
  timestamp: string | null;
}

export interface OrderTrackingResponse {
  order_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: OrderStatus;
  eta_minutes: number;
  delivery_address: string | null;
  can_cancel: boolean;
  preparing_at: string | null;
  out_for_delivery_at: string | null;
  delivered_at: string | null;
  created_at: string;
  updated_at: string;
  cancelled_at: string | null;
  cancellation_reason: string | null;
  timeline: OrderTimelineStep[];
}

export interface ChatResponse {
  conversation_id: string;
  response: string;
  workflow_status: string;
  intent: string | null;
  needs_clarification: boolean;
  selected_restaurant: Record<string, unknown> | null;
  restaurants: Record<string, unknown>[];
  dishes: Record<string, unknown>[];
  cart: Record<string, unknown> | null;
  checkout_preview: Record<string, unknown> | null;
  pending_confirmation: Record<string, unknown> | null;
  order: Record<string, unknown> | null;
}

/** Public session metadata safe to expose to Client Components (never includes accessToken). */
export interface PublicSessionInfo {
  userId: string;
  tokenScope: TokenScope;
  expiresAt: string;
}
