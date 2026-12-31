"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  CheckCircle2,
  Minus,
  Plus,
  ShoppingBag,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { useCart } from "@/components/commerce/cart-provider";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { CartResponse } from "@/types/api";

const MAX_ITEM_QUANTITY = 100;

export interface AddToCartControlProps {
  dishId: string;
  dishName: string;
  restaurantIsOpen: boolean;
}

export function AddToCartControl({
  dishId,
  dishName,
  restaurantIsOpen,
}: AddToCartControlProps) {
  const router = useRouter();
  const { session, loading: authLoading, setSessionInfo } = useAuth();
  const { cart, loading: cartLoading, setCart, refreshCart } = useCart();

  const existingQty =
    session && cart
      ? (cart.items.find((item) => item.dish_id === dishId)?.quantity ?? 0)
      : 0;
  const remaining = Math.max(0, MAX_ITEM_QUANTITY - existingQty);
  const atLimit = Boolean(session && !cartLoading && cart && remaining === 0);

  const [quantity, setQuantity] = useState(1);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [addedMsg, setAddedMsg] = useState<string | null>(null);

  // Keep selected additional quantity within the remaining allowance when cart updates.
  useEffect(() => {
    if (remaining > 0 && quantity > remaining) {
      setQuantity(remaining);
    } else if (remaining === 0 && quantity !== 1) {
      setQuantity(1);
    }
  }, [remaining, quantity]);

  const effectiveMax = session && cart ? remaining : MAX_ITEM_QUANTITY;
  const safeQuantity =
    effectiveMax > 0 ? Math.min(Math.max(1, quantity), effectiveMax) : 0;

  async function handleAdd() {
    if (submitting || atLimit || (session && cartLoading)) return;
    if (!session) {
      router.push(`/login?next=${encodeURIComponent(`/dishes/${dishId}`)}`);
      return;
    }

    setError(null);
    setAddedMsg(null);
    setSubmitting(true);
    try {
      const expectedVersion =
        cart && cart.id && cart.version >= 1 ? cart.version : undefined;
      const res = await apiFetch<CartResponse>("/api/cart/items", {
        method: "POST",
        body: {
          dish_id: dishId,
          quantity: safeQuantity,
          ...(expectedVersion !== undefined
            ? { expected_version: expectedVersion }
            : {}),
        },
      });
      setCart(res.data);
      setQuantity(1);
      setAddedMsg(`Added ${safeQuantity} × ${dishName} to your cart.`);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setSessionInfo(null);
          router.replace(`/login?next=${encodeURIComponent(`/dishes/${dishId}`)}`);
          return;
        }
        if (err.status === 409) {
          // Never blindly retry a conflicting mutation — refresh authoritative state and inform user.
          await refreshCart();
          setError(
            `${err.message} Your cart view has been refreshed — please review before trying again.`,
          );
          return;
        }
        setError(err.message);
      } else {
        setError("Unable to add this item to your cart right now.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <div className="inline-flex h-11 items-center rounded-full border border-border-strong bg-surface px-1">
          <button
            type="button"
            aria-label="Decrease quantity"
            disabled={atLimit || safeQuantity <= 1 || submitting || (Boolean(session) && cartLoading)}
            onClick={() => setQuantity((q) => Math.max(1, q - 1))}
            className="flex h-9 w-9 items-center justify-center rounded-full text-charcoal hover:bg-sand disabled:opacity-40"
          >
            <Minus className="h-4 w-4" aria-hidden="true" />
          </button>
          <span className="w-8 text-center text-sm font-bold text-charcoal">
            {atLimit ? 0 : safeQuantity}
          </span>
          <button
            type="button"
            aria-label="Increase quantity"
            disabled={
              atLimit ||
              safeQuantity >= effectiveMax ||
              submitting ||
              (Boolean(session) && cartLoading)
            }
            onClick={() => setQuantity((q) => Math.min(effectiveMax, q + 1))}
            className="flex h-9 w-9 items-center justify-center rounded-full text-charcoal hover:bg-sand disabled:opacity-40"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <Button
          type="button"
          size="lg"
          loading={submitting}
          disabled={authLoading || !restaurantIsOpen || atLimit || (Boolean(session) && cartLoading)}
          onClick={handleAdd}
        >
          <ShoppingBag className="h-4 w-4" aria-hidden="true" />
          {!restaurantIsOpen
            ? "Restaurant closed"
            : !session
              ? "Sign in to add"
              : cartLoading
                ? "Loading cart..."
                : atLimit
                  ? `Limit reached (${MAX_ITEM_QUANTITY})`
                  : existingQty > 0
                    ? `Add ${safeQuantity} more`
                    : "Add to cart"}
        </Button>
      </div>

      {session && existingQty > 0 && (
        <p className="text-xs text-muted">
          {atLimit
            ? `You already have the maximum of ${MAX_ITEM_QUANTITY} of this dish in your cart.`
            : `${existingQty} already in cart · up to ${remaining} more allowed (max ${MAX_ITEM_QUANTITY} per dish).`}
        </p>
      )}

      {!restaurantIsOpen && (
        <p className="text-xs text-muted">
          Ordering is paused while this restaurant is closed.
        </p>
      )}

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {addedMsg && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-herb/25 bg-herb-soft px-4 py-3 text-sm text-herb"
        >
          <span className="inline-flex items-center gap-2 font-medium">
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            {addedMsg}
          </span>
          <Link href="/cart" className="font-bold text-herb underline">
            View cart
          </Link>
        </div>
      )}
    </div>
  );
}
