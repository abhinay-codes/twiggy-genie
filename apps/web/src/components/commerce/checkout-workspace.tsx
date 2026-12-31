"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { useCart } from "@/components/commerce/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { classifyOrderPlacementError } from "@/lib/schemas/commerce";
import { formatINR } from "@/lib/utils";
import type { CheckoutPreviewResponse, OrderResponse } from "@/types/api";

export function CheckoutWorkspace() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();
  const { refreshCart } = useCart();

  // Preview and confirmation tokens live STRICTLY in component memory (never storage/URL/cookies).
  const [preview, setPreview] = useState<CheckoutPreviewResponse | null>(null);
  const [placedOrder, setPlacedOrder] = useState<OrderResponse | null>(null);

  const [addressOverride, setAddressOverride] = useState("");
  const [standardConfirmed, setStandardConfirmed] = useState(false);
  const [highValueConfirmed, setHighValueConfirmed] = useState(false);

  const [loadingPreview, setLoadingPreview] = useState(true);
  const [placing, setPlacing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ambiguousOutcome, setAmbiguousOutcome] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const placingRef = useRef(false);

  const requestPreview = useCallback(
    async (override?: string) => {
      setLoadingPreview(true);
      setError(null);
      setAmbiguousOutcome(false);
      setStandardConfirmed(false);
      setHighValueConfirmed(false);
      setPreview(null);
      try {
        const res = await apiFetch<CheckoutPreviewResponse>("/api/checkout/preview", {
          method: "POST",
          body: {
            ...(override && override.trim()
              ? { delivery_address: override.trim() }
              : {}),
          },
        });
        setPreview(res.data);
        setNowMs(Date.now());
      } catch (err) {
        if (err instanceof ApiError) {
          if (err.status === 401) {
            setSessionInfo(null);
            router.replace("/login?next=/checkout");
            return;
          }
          setError(err.message);
        } else {
          setError("Unable to create a checkout preview right now.");
        }
      } finally {
        setLoadingPreview(false);
      }
    },
    [router, setSessionInfo],
  );

  useEffect(() => {
    void requestPreview();
  }, [requestPreview]);

  useEffect(() => {
    if (!preview || placedOrder) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [preview, placedOrder]);

  const expiresMs = preview ? Date.parse(preview.expires_at) : 0;
  const remainingSeconds = preview
    ? Math.max(0, Math.floor((expiresMs - nowMs) / 1000))
    : 0;
  const isExpired = Boolean(preview && remainingSeconds <= 0);
  const needsHv = Boolean(preview?.requires_high_value_confirm);
  const hvTokenMissing = Boolean(needsHv && !preview?.high_value_confirmation_token);

  async function handlePlaceOrder() {
    if (!preview || placingRef.current || placing || isExpired || hvTokenMissing) return;
    if (!standardConfirmed || (needsHv && !highValueConfirmed)) return;

    placingRef.current = true;
    setError(null);
    setAmbiguousOutcome(false);
    setPlacing(true);
    try {
      const res = await apiFetch<OrderResponse>("/api/orders", {
        method: "POST",
        body: {
          preview_id: preview.preview_id,
          confirmation_token: preview.confirmation_token,
          ...(needsHv && preview.high_value_confirmation_token
            ? { high_value_confirmation_token: preview.high_value_confirmation_token }
            : {}),
        },
      });
      setPlacedOrder(res.data);
      setPreview(null); // Drop confirmation tokens from memory immediately upon success.
      await refreshCart();
    } catch (err) {
      const classified = classifyOrderPlacementError(err);
      if (classified.kind === "unauthorized") {
        setSessionInfo(null);
        router.replace("/login?next=/checkout");
        return;
      }
      if (classified.kind === "ambiguous") {
        // Invalidate local preview/tokens when commit outcome is unknown so the user
        // cannot blindly retry with a potentially consumed token before checking /orders.
        setPreview(null);
        setStandardConfirmed(false);
        setHighValueConfirmed(false);
        setAmbiguousOutcome(true);
        setError(classified.message);
        return;
      }
      if (classified.kind === "stale_preview") {
        // Price drift, expired/used preview, or HV failure — clear stale tokens and force fresh preview.
        setPreview(null);
        setStandardConfirmed(false);
        setHighValueConfirmed(false);
        setError(classified.message);
        return;
      }
      setError(classified.message);
    } finally {
      placingRef.current = false;
      setPlacing(false);
    }
  }

  if (placedOrder) {
    return (
      <Card elevated className="mx-auto max-w-2xl p-7 text-center sm:p-9">
        <span className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-herb-soft text-herb">
          <CheckCircle2 className="h-8 w-8" aria-hidden="true" />
        </span>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-3xl font-bold text-charcoal">
          Order confirmed!
        </h2>
        <p className="mt-2 text-sm text-muted">
          Order <span className="font-mono font-semibold text-charcoal">{placedOrder.id}</span>{" "}
          from <strong>{placedOrder.restaurant_name}</strong> has been confirmed by the backend.
        </p>

        <div className="mt-6 rounded-2xl bg-sand/70 p-4 text-left text-sm">
          <div className="flex justify-between py-1">
            <span className="text-muted">Status</span>
            <Badge tone="coral">{placedOrder.status}</Badge>
          </div>
          <div className="flex justify-between py-1">
            <span className="text-muted">Total</span>
            <span className="font-bold text-charcoal">
              {formatINR(placedOrder.total_amount)}
            </span>
          </div>
          <div className="flex justify-between py-1">
            <span className="text-muted">Estimated prep + travel</span>
            <span className="font-semibold text-charcoal">
              {placedOrder.eta_minutes} min
            </span>
          </div>
        </div>

        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Link
            href={`/orders/${encodeURIComponent(placedOrder.id)}`}
            className="inline-flex h-11 items-center rounded-full bg-coral px-5 text-sm font-semibold text-white hover:bg-coral-hover"
          >
            View &amp; track order
          </Link>
          <Link
            href="/orders"
            className="inline-flex h-11 items-center rounded-full border border-border-strong bg-surface px-5 text-sm font-semibold text-charcoal hover:bg-sand"
          >
            Order history
          </Link>
        </div>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <Link
          href="/cart"
          className="inline-flex items-center gap-1.5 text-sm font-semibold text-charcoal-soft hover:text-coral"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to cart
        </Link>
      </div>

      {/* Optional one-time delivery address override */}
      <Card className="p-5">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <Input
            label="One-time delivery address override (optional)"
            value={addressOverride}
            onChange={(e) => setAddressOverride(e.target.value)}
            placeholder="Leave empty to use your saved profile address"
            disabled={loadingPreview || placing}
          />
          <Button
            type="button"
            variant="secondary"
            loading={loadingPreview}
            disabled={placing}
            onClick={() => void requestPreview(addressOverride)}
            className="h-11 shrink-0"
          >
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            Refresh preview
          </Button>
        </div>
      </Card>

      {error && (
        <div
          role="alert"
          className={
            ambiguousOutcome
              ? "flex flex-wrap items-start justify-between gap-3 rounded-2xl border border-saffron/35 bg-saffron-soft px-4 py-3 text-sm text-charcoal"
              : "flex flex-wrap items-start justify-between gap-3 rounded-2xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
          }
        >
          <span className="inline-flex items-start gap-2.5">
            {ambiguousOutcome ? (
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-saffron" aria-hidden="true" />
            ) : (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            )}
            <span>{error}</span>
          </span>
          <div className="flex flex-wrap items-center gap-2">
            {ambiguousOutcome && (
              <Link
                href="/orders"
                className="inline-flex h-9 items-center rounded-full bg-coral px-3.5 text-sm font-semibold text-white transition-colors hover:bg-coral-hover"
              >
                Check Order History
              </Link>
            )}
            {!preview && !loadingPreview && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => void requestPreview(addressOverride)}
              >
                Generate fresh preview
              </Button>
            )}
          </div>
        </div>
      )}

      {loadingPreview ? (
        <Card className="space-y-4 p-7" aria-busy="true" aria-label="Generating preview">
          <Skeleton className="h-7 w-56" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-12 w-full" />
        </Card>
      ) : preview ? (
        <div className="grid gap-6 lg:grid-cols-12">
          <div className="space-y-5 lg:col-span-7">
            <Card className="p-6">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-4">
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                    Preview for
                  </p>
                  <h2 className="font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
                    {preview.restaurant_name}
                  </h2>
                </div>
                <Badge tone={isExpired ? "berry" : "herb"}>
                  <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                  {isExpired
                    ? "Preview expired"
                    : `Expires in ${Math.floor(remainingSeconds / 60)}:${String(remainingSeconds % 60).padStart(2, "0")}`}
                </Badge>
              </div>

              <ul className="divide-y divide-border">
                {preview.items.map((item, idx) => (
                  <li
                    key={`${item.dish_id ?? item.dish_name}-${idx}`}
                    className="flex items-start justify-between gap-4 py-3.5 text-sm"
                  >
                    <div>
                      <p className="font-semibold text-charcoal">
                        {item.quantity} × {item.dish_name}
                      </p>
                      <p className="text-xs text-muted">
                        {item.veg_type}
                        {item.jain_friendly ? " · Jain-friendly" : ""}
                        {item.allergens.length > 0
                          ? ` · Contains: ${item.allergens.map((a) => a.replace("_", " ")).join(", ")}`
                          : " · No listed allergens"}
                      </p>
                    </div>
                    <span className="shrink-0 font-bold text-charcoal">
                      {formatINR(item.line_total)}
                    </span>
                  </li>
                ))}
              </ul>

              <div className="mt-2 space-y-2 border-t border-border pt-4 text-sm">
                <div className="flex justify-between">
                  <span className="text-muted">Subtotal</span>
                  <span className="font-semibold text-charcoal">
                    {formatINR(preview.subtotal)}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted">Delivery fee</span>
                  <span className="font-semibold text-charcoal">
                    {formatINR(preview.delivery_fee)}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted">Tax</span>
                  <span className="font-semibold text-charcoal">
                    {formatINR(preview.tax_amount)}
                  </span>
                </div>
                <div className="flex justify-between border-t border-border pt-3 text-base font-bold text-charcoal">
                  <span>Total ({preview.currency})</span>
                  <span>{formatINR(preview.total_amount)}</span>
                </div>
              </div>

              <div className="mt-4 flex flex-wrap gap-x-6 gap-y-2 rounded-xl bg-sand/70 px-4 py-3 text-xs text-charcoal-soft">
                <span>
                  ETA: <strong>{preview.eta_minutes} min</strong> ({preview.eta_source})
                </span>
                {preview.delivery_address && (
                  <span>
                    Deliver to: <strong>{preview.delivery_address}</strong>
                  </span>
                )}
              </div>
            </Card>
          </div>

          <div className="lg:col-span-5">
            <Card elevated className="sticky top-24 space-y-5 p-6">
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-herb" aria-hidden="true" />
                <h2 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
                  Confirm order
                </h2>
              </div>

              {preview.exceeds_budget && (
                <div className="flex items-start gap-2 rounded-xl border border-saffron/30 bg-saffron-soft px-3.5 py-2.5 text-xs text-charcoal-soft">
                  <AlertTriangle
                    className="mt-0.5 h-4 w-4 shrink-0 text-saffron"
                    aria-hidden="true"
                  />
                  <span>
                    Total exceeds your advisory budget
                    {preview.budget_remaining !== null
                      ? ` (${formatINR(preview.budget_remaining)} remaining).`
                      : "."}{" "}
                    This warning does not block ordering.
                  </span>
                </div>
              )}

              {needsHv && (
                <div className="space-y-3 rounded-2xl border border-coral/40 bg-coral-soft p-4">
                  <div className="flex items-start gap-2 text-sm font-semibold text-coral">
                    <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                    <span>High-value order safeguard (&gt; ₹2,000.00)</span>
                  </div>
                  <p className="text-xs text-charcoal-soft">
                    {preview.confirmation_message ??
                      "This order strictly exceeds ₹2,000.00 and requires an explicit high-value confirmation step backed by the server-issued token."}
                  </p>
                  {hvTokenMissing ? (
                    <p role="alert" className="text-xs font-semibold text-berry">
                      Missing server high-value confirmation token. Please refresh
                      the preview before placing this order.
                    </p>
                  ) : (
                    <label className="flex cursor-pointer items-start gap-2 text-xs font-medium text-charcoal">
                      <input
                        type="checkbox"
                        checked={highValueConfirmed}
                        onChange={(e) => setHighValueConfirmed(e.target.checked)}
                        className="mt-0.5 h-4 w-4 rounded accent-coral"
                        disabled={placing || isExpired}
                      />
                      <span>
                        I explicitly confirm placing this high-value order totaling{" "}
                        <strong>{formatINR(preview.total_amount)}</strong>.
                      </span>
                    </label>
                  )}
                </div>
              )}

              <label className="flex cursor-pointer items-start gap-2 text-sm text-charcoal">
                <input
                  type="checkbox"
                  checked={standardConfirmed}
                  onChange={(e) => setStandardConfirmed(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded accent-coral"
                  disabled={placing || isExpired}
                />
                <span>
                  I have reviewed the items, allergens, and total of{" "}
                  <strong>{formatINR(preview.total_amount)}</strong>.
                </span>
              </label>

              <p className="text-xs text-muted">
                No payment gateway is integrated yet — placing confirms the order
                record directly with Twiggy Genie&apos;s backend. Confirmation tokens
                stay strictly in memory and are cleared on submit or refresh.
              </p>

              <Button
                type="button"
                size="lg"
                className="w-full"
                loading={placing}
                disabled={
                  isExpired ||
                  hvTokenMissing ||
                  !standardConfirmed ||
                  (needsHv && !highValueConfirmed)
                }
                onClick={handlePlaceOrder}
              >
                {isExpired
                  ? "Preview expired — refresh above"
                  : placing
                    ? "Placing order..."
                    : `Place order (${formatINR(preview.total_amount)})`}
              </Button>
            </Card>
          </div>
        </div>
      ) : null}
    </div>
  );
}
