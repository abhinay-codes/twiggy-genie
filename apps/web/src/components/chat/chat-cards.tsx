"use client";

import { useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Flame,
  Leaf,
  MapPin,
  ReceiptIndianRupee,
  ShieldAlert,
  ShoppingBag,
  Star,
  Store,
  UtensilsCrossed,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { formatOptionalTimestamp } from "@/lib/chat/presentation";
import { formatPriceBand, SPICE_LABELS, VEG_TYPE_META } from "@/lib/schemas/catalog";
import type {
  ChatCartCardData,
  ChatDishCardData,
  ChatOrderCardData,
  ChatPendingConfirmation,
  ChatPreviewCardData,
  ChatRestaurantCardData,
} from "@/lib/schemas/chat";
import { ORDER_STATUS_META } from "@/lib/schemas/commerce";
import { formatINR } from "@/lib/utils";
import type { OrderStatus } from "@/types/api";

const INITIAL_VISIBLE_CARDS = 6;
const INITIAL_VISIBLE_ORDER_ITEMS = 4;

export function ChatSelectedRestaurantChip({
  restaurant,
}: {
  restaurant: ChatRestaurantCardData;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-sand/70 px-3.5 py-2 text-xs">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Store className="h-3.5 w-3.5 shrink-0 text-coral" aria-hidden="true" />
        <span className="truncate font-bold text-charcoal">{restaurant.name}</span>
        {restaurant.cuisine && <span className="text-muted">· {restaurant.cuisine}</span>}
        {restaurant.is_open !== undefined && (
          <Badge
            tone={restaurant.is_open ? "herb" : "neutral"}
            className="px-2 py-0.5 text-[10px]"
          >
            {restaurant.is_open ? "Open" : "Closed"}
          </Badge>
        )}
      </div>
      <Link
        href={`/restaurants/${encodeURIComponent(restaurant.id)}`}
        className="inline-flex shrink-0 items-center gap-1 font-semibold text-coral hover:underline"
      >
        Open restaurant
        <ArrowRight className="h-3 w-3" aria-hidden="true" />
      </Link>
    </div>
  );
}

export function ChatRestaurantsList({
  restaurants,
}: {
  restaurants: ChatRestaurantCardData[];
}) {
  const [expanded, setExpanded] = useState(false);
  if (restaurants.length === 0) return null;

  const hasMore = restaurants.length > INITIAL_VISIBLE_CARDS;
  const visible = expanded ? restaurants : restaurants.slice(0, INITIAL_VISIBLE_CARDS);

  return (
    <section aria-label="Recommended restaurants" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 px-0.5">
        <div className="flex items-center gap-2">
          <Store className="h-3.5 w-3.5 text-coral" aria-hidden="true" />
          <h3 className="text-xs font-bold uppercase tracking-wider text-charcoal-soft">
            Restaurants
          </h3>
          <Badge tone="neutral" className="px-2 py-0.5 text-[10px]">
            {restaurants.length}
          </Badge>
        </div>
        <Link
          href="/restaurants"
          className="inline-flex items-center gap-1 text-[11px] font-semibold text-coral hover:underline"
        >
          Browse all
          <ArrowRight className="h-3 w-3" aria-hidden="true" />
        </Link>
      </div>

      <div className="grid gap-2.5 sm:grid-cols-2">
        {visible.map((r) => (
          <Link
            key={r.id}
            href={`/restaurants/${encodeURIComponent(r.id)}`}
            className="group block rounded-2xl focus-visible:outline-coral"
          >
            <Card interactive className="flex h-full flex-col gap-2.5 p-3.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-sm font-bold text-charcoal group-hover:text-coral">
                    {r.name}
                  </p>
                  <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-xs text-muted">
                    {r.cuisine && <span>{r.cuisine}</span>}
                    <span className="font-mono text-[10px] text-muted/80">#{r.id}</span>
                  </p>
                </div>
                {r.rating !== undefined && (
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-saffron-soft px-2 py-0.5 text-[11px] font-bold text-saffron">
                    <Star className="h-3 w-3 fill-current" aria-hidden="true" />
                    {r.rating.toFixed(1)}
                  </span>
                )}
              </div>

              <div className="mt-auto flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-[11px] text-muted">
                {r.city && (
                  <span className="inline-flex items-center gap-1">
                    <MapPin className="h-3 w-3" aria-hidden="true" />
                    {r.city}
                  </span>
                )}
                {r.price_band !== undefined && (
                  <span className="font-semibold text-charcoal">
                    {formatPriceBand(r.price_band)}
                  </span>
                )}
                {r.open_hours && (
                  <span className="inline-flex items-center gap-1">
                    <Clock className="h-3 w-3" aria-hidden="true" />
                    {r.open_hours}
                  </span>
                )}
                {r.is_open !== undefined && (
                  <Badge
                    tone={r.is_open ? "herb" : "neutral"}
                    className="px-2 py-0.5 text-[10px]"
                  >
                    {r.is_open ? "Open" : "Closed"}
                  </Badge>
                )}
              </div>
            </Card>
          </Link>
        ))}
      </div>

      {hasMore && (
        <div className="flex justify-center pt-0.5">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setExpanded((prev) => !prev)}
            className="h-8 text-xs font-semibold text-coral hover:bg-coral-soft"
          >
            {expanded ? (
              <>
                <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                Show fewer restaurants
              </>
            ) : (
              <>
                <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                Show all {restaurants.length} restaurants
              </>
            )}
          </Button>
        </div>
      )}
    </section>
  );
}

export function ChatDishesList({
  dishes,
  restaurant,
}: {
  dishes: ChatDishCardData[];
  restaurant?: ChatRestaurantCardData | null;
}) {
  const [expanded, setExpanded] = useState(false);
  if (dishes.length === 0) return null;

  const hasMore = dishes.length > INITIAL_VISIBLE_CARDS;
  const visible = expanded ? dishes : dishes.slice(0, INITIAL_VISIBLE_CARDS);

  return (
    <section aria-label="Menu dishes" className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 px-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <UtensilsCrossed className="h-3.5 w-3.5 shrink-0 text-coral" aria-hidden="true" />
          <h3 className="text-xs font-bold uppercase tracking-wider text-charcoal-soft">
            Dishes
            {restaurant?.name ? ` · ${restaurant.name}` : ""}
          </h3>
          <Badge tone="neutral" className="px-2 py-0.5 text-[10px]">
            {dishes.length}
          </Badge>
        </div>
        {restaurant?.id && (
          <Link
            href={`/restaurants/${encodeURIComponent(restaurant.id)}`}
            className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold text-coral hover:underline"
          >
            View full menu
            <ArrowRight className="h-3 w-3" aria-hidden="true" />
          </Link>
        )}
      </div>

      <div className="grid gap-2.5 sm:grid-cols-2">
        {visible.map((d) => {
          const vegMeta = d.veg_type ? VEG_TYPE_META[d.veg_type] : null;
          const hasAllergensArray = Array.isArray(d.allergens);
          const allergens = d.allergens ?? [];
          return (
            <Link
              key={d.id}
              href={`/dishes/${encodeURIComponent(d.id)}`}
              className="group block rounded-2xl focus-visible:outline-coral"
            >
              <Card interactive className="flex h-full flex-col gap-2 p-3.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-1">
                      {vegMeta && (
                        <Badge tone={vegMeta.tone} className="px-2 py-0.5 text-[10px]">
                          {vegMeta.label}
                        </Badge>
                      )}
                      {d.jain_friendly && (
                        <Badge tone="herb" className="px-2 py-0.5 text-[10px]">
                          <Leaf className="h-2.5 w-2.5" aria-hidden="true" />
                          Jain
                        </Badge>
                      )}
                      {d.rating !== undefined && (
                        <span className="inline-flex items-center gap-0.5 rounded-full bg-saffron-soft px-1.5 py-0.5 text-[10px] font-bold text-saffron">
                          <Star className="h-2.5 w-2.5 fill-current" aria-hidden="true" />
                          {d.rating.toFixed(1)}
                        </span>
                      )}
                    </div>
                    <p className="text-sm font-bold text-charcoal group-hover:text-coral">
                      {d.name}
                    </p>
                  </div>
                  {d.price !== undefined && (
                    <span className="shrink-0 text-sm font-bold text-charcoal">
                      {formatINR(d.price)}
                    </span>
                  )}
                </div>

                <div className="mt-auto space-y-1.5">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
                    {d.spice_level !== undefined && (
                      <span className="inline-flex items-center gap-1">
                        <Flame className="h-3 w-3 text-coral/80" aria-hidden="true" />
                        {SPICE_LABELS[d.spice_level] ?? `Level ${d.spice_level}`}
                      </span>
                    )}
                    {d.prep_minutes !== undefined && (
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3" aria-hidden="true" />
                        {d.prep_minutes} min prep
                      </span>
                    )}
                    {!restaurant?.id && d.restaurant_id && (
                      <span className="font-mono text-[10px] text-muted/80">
                        #{d.restaurant_id}
                      </span>
                    )}
                  </div>

                  {hasAllergensArray && (
                    <p
                      className={
                        allergens.length > 0
                          ? "flex items-start gap-1 text-[11px] text-saffron"
                          : "text-[11px] text-muted"
                      }
                    >
                      {allergens.length > 0 ? (
                        <>
                          <AlertTriangle
                            className="mt-0.5 h-3 w-3 shrink-0"
                            aria-hidden="true"
                          />
                          <span>Allergens: {allergens.join(", ")}</span>
                        </>
                      ) : (
                        <span>No listed allergens</span>
                      )}
                    </p>
                  )}
                </div>
              </Card>
            </Link>
          );
        })}
      </div>

      {hasMore && (
        <div className="flex justify-center pt-0.5">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setExpanded((prev) => !prev)}
            className="h-8 text-xs font-semibold text-coral hover:bg-coral-soft"
          >
            {expanded ? (
              <>
                <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
                Show fewer dishes
              </>
            ) : (
              <>
                <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                Show all {dishes.length} dishes
              </>
            )}
          </Button>
        </div>
      )}
    </section>
  );
}

export function ChatCartCard({ cart }: { cart: ChatCartCardData }) {
  const itemCount = cart.items.reduce((sum, item) => sum + item.quantity, 0);

  return (
    <Card className="space-y-3 bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <ShoppingBag className="h-4 w-4 text-coral" aria-hidden="true" />
          <span className="text-sm font-bold text-charcoal">
            {cart.restaurant_name ? `Cart · ${cart.restaurant_name}` : "Your cart"}
          </span>
          {itemCount > 0 && (
            <Badge tone="neutral" className="px-2 py-0.5 text-[10px]">
              {itemCount} {itemCount === 1 ? "item" : "items"}
            </Badge>
          )}
        </div>
        <Link
          href={cart.items.length > 0 ? "/cart" : "/restaurants"}
          className="inline-flex items-center gap-1 text-xs font-semibold text-coral hover:underline"
        >
          {cart.items.length > 0 ? "Edit or remove items" : "Browse restaurants"}
          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Link>
      </div>

      {cart.items.length === 0 ? (
        <p className="text-xs text-muted">Your cart is currently empty.</p>
      ) : (
        <ul className="divide-y divide-border text-xs">
          {cart.items.map((item, idx) => (
            <li
              key={`${item.dish_id ?? item.dish_name}-${idx}`}
              className="flex items-center justify-between gap-3 py-1.5"
            >
              <span className="text-charcoal">
                <span className="font-semibold">{item.quantity} ×</span> {item.dish_name}
                {item.unit_price !== undefined && (
                  <span className="ml-1.5 text-[11px] text-muted">
                    ({formatINR(item.unit_price)} ea)
                  </span>
                )}
              </span>
              {item.line_total !== undefined && (
                <span className="shrink-0 font-semibold text-charcoal">
                  {formatINR(item.line_total)}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}

      {cart.subtotal !== undefined && (
        <div className="flex items-center justify-between border-t border-border pt-2 text-sm">
          <span className="text-muted">Subtotal ({cart.currency ?? "INR"})</span>
          <span className="font-bold text-charcoal">{formatINR(cart.subtotal)}</span>
        </div>
      )}

      {cart.exceeds_budget ? (
        <p className="flex items-center gap-1.5 text-xs text-saffron">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          Exceeds your advisory budget
          {cart.budget_remaining !== undefined && cart.budget_remaining !== null
            ? ` by ${formatINR(Math.abs(cart.budget_remaining))}`
            : ""}{" "}
          (warning only).
        </p>
      ) : (
        cart.budget_remaining !== undefined &&
        cart.budget_remaining !== null &&
        cart.items.length > 0 && (
          <p className="text-xs text-muted">
            Budget remaining: <strong className="text-charcoal">{formatINR(cart.budget_remaining)}</strong>{" "}
            (advisory).
          </p>
        )
      )}
    </Card>
  );
}

export function ChatPreviewCard({ preview }: { preview: ChatPreviewCardData }) {
  const expiresLabel = formatOptionalTimestamp(preview.expires_at);

  return (
    <Card className="space-y-3 border-coral/35 bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <ReceiptIndianRupee className="h-4 w-4 text-coral" aria-hidden="true" />
          <span className="text-sm font-bold text-charcoal">
            Checkout preview
            {preview.restaurant_name ? ` · ${preview.restaurant_name}` : ""}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone="saffron" className="px-2 py-0.5 text-[10px]">
            Not placed yet
          </Badge>
          {preview.requires_high_value_confirm && (
            <Badge tone="coral" className="px-2 py-0.5 text-[10px]">
              <ShieldAlert className="h-3 w-3" aria-hidden="true" />
              High-value (&gt; ₹2,000)
            </Badge>
          )}
        </div>
      </div>

      {preview.items.length > 0 && (
        <ul className="divide-y divide-border text-xs">
          {preview.items.map((item, idx) => (
            <li
              key={`${item.dish_id ?? item.dish_name}-${idx}`}
              className="flex items-center justify-between gap-3 py-1.5"
            >
              <span className="text-charcoal">
                <span className="font-semibold">{item.quantity} ×</span> {item.dish_name}
                {item.unit_price !== undefined && (
                  <span className="ml-1.5 text-[11px] text-muted">
                    ({formatINR(item.unit_price)} ea)
                  </span>
                )}
              </span>
              {item.line_total !== undefined && (
                <span className="shrink-0 font-semibold text-charcoal">
                  {formatINR(item.line_total)}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="space-y-1 border-t border-border pt-2 text-xs">
        {preview.subtotal !== undefined && (
          <div className="flex justify-between">
            <span className="text-muted">Subtotal</span>
            <span>{formatINR(preview.subtotal)}</span>
          </div>
        )}
        {preview.delivery_fee !== undefined && (
          <div className="flex justify-between">
            <span className="text-muted">Delivery fee</span>
            <span>{formatINR(preview.delivery_fee)}</span>
          </div>
        )}
        {preview.tax_amount !== undefined && (
          <div className="flex justify-between">
            <span className="text-muted">Tax</span>
            <span>{formatINR(preview.tax_amount)}</span>
          </div>
        )}
        {preview.total_amount !== undefined && (
          <div className="flex justify-between border-t border-border pt-1.5 text-sm font-bold text-charcoal">
            <span>Total ({preview.currency ?? "INR"})</span>
            <span>{formatINR(preview.total_amount)}</span>
          </div>
        )}
      </div>

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
        {preview.eta_minutes !== undefined && (
          <span>
            ETA: <strong className="text-charcoal">{preview.eta_minutes} min</strong>
            {preview.eta_source ? ` (${preview.eta_source})` : ""}
          </span>
        )}
        {preview.delivery_address && (
          <span>
            Deliver to: <strong className="text-charcoal">{preview.delivery_address}</strong>
          </span>
        )}
        {expiresLabel && (
          <span>
            Preview expires: <strong className="text-charcoal">{expiresLabel}</strong>
          </span>
        )}
      </div>

      {preview.exceeds_budget && (
        <p className="flex items-center gap-1.5 text-xs text-saffron">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          Exceeds your advisory budget
          {preview.budget_remaining !== undefined && preview.budget_remaining !== null
            ? ` by ${formatINR(Math.abs(preview.budget_remaining))}`
            : ""}{" "}
          (warning only).
        </p>
      )}

      {preview.confirmation_message && (
        <p className="rounded-xl bg-coral-soft px-3 py-2 text-xs text-charcoal-soft">
          {preview.confirmation_message}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-end gap-3 border-t border-border pt-2">
        <Link
          href="/checkout"
          className="inline-flex items-center gap-1 text-xs font-semibold text-coral hover:underline"
        >
          Open manual checkout
          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Link>
      </div>
    </Card>
  );
}

export function ChatOrderCard({ order }: { order: ChatOrderCardData }) {
  const [itemsExpanded, setItemsExpanded] = useState(false);
  const id = order.id ?? order.order_id;
  const statusKey = order.status as OrderStatus | undefined;
  const meta =
    statusKey && statusKey in ORDER_STATUS_META
      ? ORDER_STATUS_META[statusKey]
      : null;

  const items = order.items ?? [];
  const hasMoreItems = items.length > INITIAL_VISIBLE_ORDER_ITEMS;
  const visibleItems = itemsExpanded
    ? items
    : items.slice(0, INITIAL_VISIBLE_ORDER_ITEMS);
  const hasBreakdown =
    order.subtotal !== undefined ||
    order.delivery_fee !== undefined ||
    order.tax_amount !== undefined;
  const timeline = order.timeline ?? [];
  const cancelledLabel = formatOptionalTimestamp(order.cancelled_at);

  return (
    <Card
      className={
        statusKey === "cancelled"
          ? "space-y-3 border-berry/30 bg-surface p-4"
          : "space-y-3 border-herb/35 bg-surface p-4"
      }
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={meta?.tone ?? "neutral"}>
            {meta?.label ?? order.status ?? "Order update"}
          </Badge>
          {order.high_value_confirmed && (
            <Badge tone="neutral" className="px-2 py-0.5 text-[10px]">
              High-value confirmed
            </Badge>
          )}
          {order.restaurant_name && (
            <span className="text-sm font-bold text-charcoal">
              {order.restaurant_name}
            </span>
          )}
        </div>
        {order.total_amount !== undefined && (
          <span className="text-sm font-bold text-charcoal">
            {formatINR(order.total_amount)}
          </span>
        )}
      </div>

      {id && <p className="font-mono text-[11px] text-muted">Order ID: {id}</p>}

      {items.length > 0 && (
        <div className="space-y-1">
          <ul className="divide-y divide-border text-xs">
            {visibleItems.map((item, idx) => (
              <li
                key={`${item.dish_id ?? item.dish_name}-${idx}`}
                className="flex items-center justify-between gap-3 py-1.5"
              >
                <span className="text-charcoal">
                  <span className="font-semibold">{item.quantity} ×</span> {item.dish_name}
                </span>
                {item.line_total !== undefined && (
                  <span className="shrink-0 font-semibold text-charcoal">
                    {formatINR(item.line_total)}
                  </span>
                )}
              </li>
            ))}
          </ul>
          {hasMoreItems && (
            <button
              type="button"
              onClick={() => setItemsExpanded((prev) => !prev)}
              className="text-[11px] font-semibold text-coral hover:underline"
            >
              {itemsExpanded
                ? "Show fewer items"
                : `Show all ${items.length} items`}
            </button>
          )}
        </div>
      )}

      {hasBreakdown && (
        <div className="space-y-1 border-t border-border pt-2 text-xs">
          {order.subtotal !== undefined && (
            <div className="flex justify-between">
              <span className="text-muted">Subtotal</span>
              <span>{formatINR(order.subtotal)}</span>
            </div>
          )}
          {order.delivery_fee !== undefined && (
            <div className="flex justify-between">
              <span className="text-muted">Delivery fee</span>
              <span>{formatINR(order.delivery_fee)}</span>
            </div>
          )}
          {order.tax_amount !== undefined && (
            <div className="flex justify-between">
              <span className="text-muted">Tax</span>
              <span>{formatINR(order.tax_amount)}</span>
            </div>
          )}
          {order.total_amount !== undefined && (
            <div className="flex justify-between border-t border-border pt-1.5 text-sm font-bold text-charcoal">
              <span>Total ({order.currency ?? "INR"})</span>
              <span>{formatINR(order.total_amount)}</span>
            </div>
          )}
        </div>
      )}

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
        {order.eta_minutes !== undefined && (
          <span>
            Snapshot ETA: <strong className="text-charcoal">{order.eta_minutes} min</strong>
          </span>
        )}
        {order.delivery_address && (
          <span>
            Deliver to: <strong className="text-charcoal">{order.delivery_address}</strong>
          </span>
        )}
        {cancelledLabel && (
          <span>
            Cancelled at: <strong className="text-charcoal">{cancelledLabel}</strong>
          </span>
        )}
      </div>

      {order.cancellation_reason && (
        <p className="text-xs text-muted">
          Reason: <span className="text-charcoal">{order.cancellation_reason}</span>
        </p>
      )}

      {timeline.length > 0 && (
        <ol className="space-y-1.5 border-t border-border pt-2.5 text-xs">
          {timeline.map((step) => {
            const stepTime = formatOptionalTimestamp(step.timestamp);
            const reached = Boolean(step.reached || step.timestamp);
            return (
              <li
                key={step.status}
                className="flex items-center justify-between gap-3"
              >
                <span className="inline-flex items-center gap-1.5">
                  <CheckCircle2
                    className={
                      reached ? "h-3.5 w-3.5 text-herb" : "h-3.5 w-3.5 text-border-strong"
                    }
                    aria-hidden="true"
                  />
                  <span
                    className={
                      step.current
                        ? "font-bold text-charcoal"
                        : reached
                          ? "text-charcoal-soft"
                          : "text-muted"
                    }
                  >
                    {step.label ?? step.status}
                  </span>
                </span>
                <span className="text-[11px] text-muted">
                  {stepTime ?? "Pending"}
                </span>
              </li>
            );
          })}
        </ol>
      )}

      {statusKey === "confirmed" && (
        <p className="text-[11px] text-muted">
          Order is confirmed in Twiggy Genie. Live restaurant POS and delivery-partner tracking are not connected.
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2">
        {id ? (
          <Link
            href={`/orders/${encodeURIComponent(id)}`}
            className="inline-flex items-center gap-1 text-xs font-semibold text-coral hover:underline"
          >
            View order details
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        ) : (
          <span />
        )}
        <Link
          href="/orders"
          className="text-xs font-medium text-muted hover:text-charcoal hover:underline"
        >
          All orders
        </Link>
      </div>
    </Card>
  );
}

export function ChatConfirmationPrompt({
  pending,
  disabled,
  onSelect,
}: {
  pending: ChatPendingConfirmation;
  disabled: boolean;
  onSelect: (message: string) => void;
}) {
  const isCancel = pending.kind === "cancel_order";
  const isHighValue = pending.kind === "high_value_order";
  const expiresLabel = formatOptionalTimestamp(pending.expires_at);

  return (
    <Card className="space-y-3 border-coral/40 bg-coral-soft/65 p-4">
      <div className="flex items-start gap-2 text-sm font-semibold text-charcoal">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-coral" aria-hidden="true" />
        <div className="min-w-0 space-y-1">
          <p>
            {isCancel
              ? "Please confirm order cancellation"
              : isHighValue
                ? "High-value order confirmation required (> ₹2,000.00)"
                : "Please confirm your order"}
          </p>
          <p className="text-xs font-normal text-charcoal-soft">
            {isCancel
              ? "Nothing has been cancelled yet. Choose an option to send your explicit response."
              : "No order has been placed yet. Choose an option to send your explicit response as a new turn."}
          </p>
          <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] font-normal text-muted">
            {pending.total_amount !== undefined && pending.total_amount !== null && (
              <span>
                Total: <strong className="text-charcoal">{formatINR(pending.total_amount)}</strong>
              </span>
            )}
            {pending.order_id && (
              <span className="font-mono">Order: {pending.order_id}</span>
            )}
            {expiresLabel && <span>Expires: {expiresLabel}</span>}
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {isCancel ? (
          <>
            <Button
              type="button"
              variant="danger"
              size="sm"
              disabled={disabled}
              onClick={() => onSelect("Confirm cancellation")}
            >
              Confirm cancellation
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={disabled}
              onClick={() => onSelect("Keep my order")}
            >
              Keep my order
            </Button>
            {pending.order_id && (
              <Link
                href={`/orders/${encodeURIComponent(pending.order_id)}`}
                className="ml-auto text-xs font-semibold text-coral hover:underline"
              >
                View order
              </Link>
            )}
          </>
        ) : (
          <>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={disabled}
              onClick={() => onSelect("Confirm")}
            >
              Confirm
            </Button>
            {/* Exact message "Cancel" matches backend `_NEGATIVE_RE` deterministically */}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={disabled}
              onClick={() => onSelect("Cancel")}
            >
              No, cancel
            </Button>
            <Link
              href="/checkout"
              className="ml-auto text-xs font-semibold text-coral hover:underline"
            >
              Review in checkout
            </Link>
          </>
        )}
      </div>
    </Card>
  );
}
