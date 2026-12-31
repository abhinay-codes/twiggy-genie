"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Leaf,
  Minus,
  Plus,
  RefreshCw,
  ShoppingBag,
  Trash2,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { useCart } from "@/components/commerce/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { formatINR } from "@/lib/utils";
import type { CartResponse } from "@/types/api";

export function CartWorkspace() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();
  const { cart, setCart, refreshCart } = useCart();

  const [initialLoading, setInitialLoading] = useState(true);
  const [busyItemId, setBusyItemId] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      setInitialLoading(true);
      try {
        const res = await apiFetch<CartResponse>("/api/cart");
        if (active) setCart(res.data);
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError) {
          if (err.status === 401) {
            setSessionInfo(null);
            router.replace("/login?next=/cart");
            return;
          }
          setError(err.message);
        } else {
          setError("Unable to load your cart right now.");
        }
      } finally {
        if (active) setInitialLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [router, setCart, setSessionInfo]);

  async function handleMutationError(err: unknown, fallback: string) {
    if (err instanceof ApiError) {
      if (err.status === 401) {
        setSessionInfo(null);
        router.replace("/login?next=/cart");
        return;
      }
      if (err.status === 409) {
        await refreshCart();
        setNotice(
          "Your cart changed elsewhere and has been refreshed. Please review the latest quantities and totals before trying again.",
        );
        setError(null);
        return;
      }
      setError(err.message);
      return;
    }
    setError(fallback);
  }

  async function updateQuantity(itemId: string, nextQty: number) {
    if (!cart || busyItemId || clearing) return;
    if (nextQty < 1 || nextQty > 100) return;
    setError(null);
    setNotice(null);
    setBusyItemId(itemId);
    try {
      const res = await apiFetch<CartResponse>(
        `/api/cart/items/${encodeURIComponent(itemId)}`,
        {
          method: "PUT",
          body: {
            quantity: nextQty,
            ...(cart.version >= 1 ? { expected_version: cart.version } : {}),
          },
        },
      );
      setCart(res.data);
    } catch (err) {
      await handleMutationError(err, "Unable to update item quantity.");
    } finally {
      setBusyItemId(null);
    }
  }

  async function removeItem(itemId: string) {
    if (!cart || busyItemId || clearing) return;
    setError(null);
    setNotice(null);
    setBusyItemId(itemId);
    try {
      const qs = cart.version >= 1 ? `?expected_version=${cart.version}` : "";
      const res = await apiFetch<CartResponse>(
        `/api/cart/items/${encodeURIComponent(itemId)}${qs}`,
        { method: "DELETE" },
      );
      setCart(res.data);
    } catch (err) {
      await handleMutationError(err, "Unable to remove item.");
    } finally {
      setBusyItemId(null);
    }
  }

  async function handleClearCart() {
    if (!cart || clearing || busyItemId) return;
    setError(null);
    setNotice(null);
    setClearing(true);
    try {
      const qs = cart.version >= 1 ? `?expected_version=${cart.version}` : "";
      const res = await apiFetch<CartResponse>(`/api/cart${qs}`, {
        method: "DELETE",
      });
      setCart(res.data);
      setConfirmClear(false);
    } catch (err) {
      await handleMutationError(err, "Unable to clear cart.");
    } finally {
      setClearing(false);
    }
  }

  if (initialLoading) {
    return (
      <Card className="space-y-4 p-7" aria-busy="true" aria-label="Loading cart">
        <Skeleton className="h-7 w-48" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-20 w-full" />
      </Card>
    );
  }

  if (!cart || cart.items.length === 0) {
    return (
      <Card className="p-10 text-center">
        <span className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-coral-soft text-coral">
          <ShoppingBag className="h-7 w-7" aria-hidden="true" />
        </span>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
          Your cart is empty
        </h2>
        <p className="mt-1.5 text-sm text-muted">
          Explore active restaurants and add dishes that fit your dietary
          preferences.
        </p>
        {error && (
          <p role="alert" className="mt-3 text-sm font-medium text-berry">
            {error}
          </p>
        )}
        <div className="mt-6 flex justify-center gap-3">
          <Link
            href="/restaurants"
            className="inline-flex h-11 items-center gap-2 rounded-full bg-coral px-5 text-sm font-semibold text-white transition-colors hover:bg-coral-hover"
          >
            Browse restaurants
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </div>
      </Card>
    );
  }

  return (
    <div className="grid gap-6 lg:grid-cols-12">
      <div className="space-y-4 lg:col-span-8">
        {notice && (
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-2xl border border-saffron/30 bg-saffron-soft px-4 py-3 text-sm text-charcoal-soft"
          >
            <RefreshCw className="mt-0.5 h-4 w-4 shrink-0 text-saffron" aria-hidden="true" />
            <span>{notice}</span>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-2xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{error}</span>
          </div>
        )}

        <Card className="p-5 sm:p-6">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-4">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                Ordering from
              </p>
              <Link
                href={
                  cart.restaurant_id
                    ? `/restaurants/${encodeURIComponent(cart.restaurant_id)}`
                    : "/restaurants"
                }
                className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal hover:text-coral"
              >
                {cart.restaurant_name ?? "Restaurant"}
              </Link>
            </div>
            <div className="flex items-center gap-2">
              {cart.restaurant_is_open === false && (
                <Badge tone="berry">Restaurant closed</Badge>
              )}
              <Badge tone="neutral">v{cart.version}</Badge>
            </div>
          </div>

          <ul className="divide-y divide-border">
            {cart.items.map((item) => {
              const busy = busyItemId === item.id;
              return (
                <li
                  key={item.id}
                  className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge
                        tone={
                          item.veg_type === "veg"
                            ? "herb"
                            : item.veg_type === "egg"
                              ? "saffron"
                              : "berry"
                        }
                        className="px-2 py-0.5 text-[11px]"
                      >
                        {item.veg_type}
                      </Badge>
                      {item.jain_friendly && (
                        <Badge tone="herb" className="px-2 py-0.5 text-[11px]">
                          <Leaf className="h-3 w-3" aria-hidden="true" />
                          Jain
                        </Badge>
                      )}
                    </div>
                    <Link
                      href={`/dishes/${encodeURIComponent(item.dish_id)}`}
                      className="block font-bold text-charcoal hover:text-coral"
                    >
                      {item.dish_name}
                    </Link>
                    <p className="text-xs text-muted">
                      {formatINR(item.unit_price)} each
                      {item.allergens.length > 0
                        ? ` · Contains: ${item.allergens.map((a) => a.replace("_", " ")).join(", ")}`
                        : " · No listed allergens"}
                    </p>
                  </div>

                  <div className="flex items-center justify-between gap-4 sm:justify-end">
                    <div className="inline-flex h-10 items-center rounded-full border border-border-strong bg-surface px-1">
                      <button
                        type="button"
                        aria-label={`Decrease quantity of ${item.dish_name}`}
                        disabled={busy || clearing || item.quantity <= 1}
                        onClick={() => void updateQuantity(item.id, item.quantity - 1)}
                        className="flex h-8 w-8 items-center justify-center rounded-full text-charcoal hover:bg-sand disabled:opacity-40"
                      >
                        <Minus className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                      <span className="w-8 text-center text-sm font-bold text-charcoal">
                        {item.quantity}
                      </span>
                      <button
                        type="button"
                        aria-label={`Increase quantity of ${item.dish_name}`}
                        disabled={busy || clearing || item.quantity >= 100}
                        onClick={() => void updateQuantity(item.id, item.quantity + 1)}
                        className="flex h-8 w-8 items-center justify-center rounded-full text-charcoal hover:bg-sand disabled:opacity-40"
                      >
                        <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    </div>

                    <p className="w-24 text-right text-sm font-bold text-charcoal">
                      {formatINR(item.line_total)}
                    </p>

                    <button
                      type="button"
                      aria-label={`Remove ${item.dish_name}`}
                      disabled={busy || clearing}
                      onClick={() => void removeItem(item.id)}
                      className="flex h-9 w-9 items-center justify-center rounded-full text-muted transition-colors hover:bg-berry-soft hover:text-berry disabled:opacity-40"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>

          <div className="mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
            <Link
              href={
                cart.restaurant_id
                  ? `/restaurants/${encodeURIComponent(cart.restaurant_id)}`
                  : "/restaurants"
              }
              className="text-sm font-semibold text-coral hover:underline"
            >
              + Add more dishes
            </Link>

            {confirmClear ? (
              <div className="flex items-center gap-2">
                <Button
                  type="button"
                  variant="danger"
                  size="sm"
                  loading={clearing}
                  onClick={handleClearCart}
                >
                  Confirm clear
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={clearing}
                  onClick={() => setConfirmClear(false)}
                >
                  Cancel
                </Button>
              </div>
            ) : (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                disabled={Boolean(busyItemId)}
                onClick={() => setConfirmClear(true)}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                Clear cart
              </Button>
            )}
          </div>
        </Card>
      </div>

      {/* Summary sidebar */}
      <div className="lg:col-span-4">
        <Card elevated className="sticky top-24 space-y-4 p-6">
          <h2 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
            Cart summary
          </h2>
          <div className="space-y-2 text-sm">
            <div className="flex items-center justify-between">
              <span className="text-muted">Items subtotal</span>
              <span className="font-bold text-charcoal">
                {formatINR(cart.subtotal)}
              </span>
            </div>
            {cart.budget_remaining !== null && (
              <div className="flex items-center justify-between">
                <span className="text-muted">Advisory budget remaining</span>
                <span
                  className={
                    cart.exceeds_budget
                      ? "font-semibold text-saffron"
                      : "font-semibold text-herb"
                  }
                >
                  {formatINR(cart.budget_remaining)}
                </span>
              </div>
            )}
          </div>

          {cart.exceeds_budget && (
            <div className="flex items-start gap-2 rounded-xl border border-saffron/30 bg-saffron-soft px-3.5 py-2.5 text-xs text-charcoal-soft">
              <AlertTriangle
                className="mt-0.5 h-4 w-4 shrink-0 text-saffron"
                aria-hidden="true"
              />
              <span>
                This subtotal exceeds your advisory profile budget. This is a
                warning only and does not block ordering.
              </span>
            </div>
          )}

          <p className="text-xs text-muted">
            Prices are fetched live from the backend. Final totals, ETA, and any
            delivery fees or taxes are calculated in your checkout preview.
          </p>

          <Link
            href="/checkout"
            className={
              cart.restaurant_is_open === false
                ? "pointer-events-none inline-flex h-12 w-full items-center justify-center gap-2 rounded-full bg-coral/40 px-5 text-sm font-semibold text-white"
                : "inline-flex h-12 w-full items-center justify-center gap-2 rounded-full bg-coral px-5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-coral-hover"
            }
            aria-disabled={cart.restaurant_is_open === false || undefined}
          >
            Review checkout preview
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </Card>
      </div>
    </div>
  );
}
