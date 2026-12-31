"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  ArrowLeft,
  CheckCircle2,
  Circle,
  RefreshCw,
  XCircle,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { ORDER_STATUS_META } from "@/lib/schemas/commerce";
import { formatINR } from "@/lib/utils";
import type { OrderResponse, OrderTrackingResponse } from "@/types/api";

export function OrderDetailWorkspace({ orderId }: { orderId: string }) {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [order, setOrder] = useState<OrderResponse | null>(null);
  const [tracking, setTracking] = useState<OrderTrackingResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [showCancel, setShowCancel] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [cancelSuccess, setCancelSuccess] = useState<string | null>(null);
  const cancellingRef = useRef(false);

  const loadOrder = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [orderRes, trackRes] = await Promise.all([
        apiFetch<OrderResponse>(`/api/orders/${encodeURIComponent(orderId)}`),
        apiFetch<OrderTrackingResponse>(
          `/api/orders/${encodeURIComponent(orderId)}/track`,
        ),
      ]);
      setOrder(orderRes.data);
      setTracking(trackRes.data);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setSessionInfo(null);
          router.replace(`/login?next=${encodeURIComponent(`/orders/${orderId}`)}`);
          return;
        }
        setError(err.message);
      } else {
        setError("Unable to load this order right now.");
      }
    } finally {
      setLoading(false);
    }
  }, [orderId, router, setSessionInfo]);

  useEffect(() => {
    void loadOrder();
  }, [loadOrder]);

  async function handleCancel() {
    if (cancellingRef.current || cancelling) return;
    cancellingRef.current = true;
    setCancelError(null);
    setCancelSuccess(null);
    setCancelling(true);
    try {
      await apiFetch<OrderResponse>(
        `/api/orders/${encodeURIComponent(orderId)}/cancel`,
        {
          method: "POST",
          body: cancelReason.trim() ? { reason: cancelReason.trim() } : {},
        },
      );
      setShowCancel(false);
      setCancelReason("");
      setCancelSuccess("Order cancellation confirmed.");
      await loadOrder();
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setSessionInfo(null);
          router.replace(`/login?next=${encodeURIComponent(`/orders/${orderId}`)}`);
          return;
        }
        setCancelError(err.message);
      } else {
        setCancelError("Unable to cancel this order right now.");
      }
    } finally {
      cancellingRef.current = false;
      setCancelling(false);
    }
  }

  if (loading) {
    return (
      <Card className="space-y-4 p-7" aria-busy="true" aria-label="Loading order">
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-28 w-full" />
        <Skeleton className="h-28 w-full" />
      </Card>
    );
  }

  if (error || !order || !tracking) {
    return (
      <Card className="p-8 text-center">
        <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-berry-soft text-berry">
          <AlertCircle className="h-6 w-6" aria-hidden="true" />
        </span>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
          Couldn&apos;t load order
        </h2>
        <p className="mt-1.5 text-sm text-muted">
          {error ?? "Order not found."}
        </p>
        <div className="mt-5 flex justify-center gap-3">
          <Button onClick={() => void loadOrder()}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            Retry
          </Button>
          <Link
            href="/orders"
            className="inline-flex h-11 items-center rounded-full border border-border-strong px-5 text-sm font-semibold text-charcoal hover:bg-sand"
          >
            Back to orders
          </Link>
        </div>
      </Card>
    );
  }

  const meta = ORDER_STATUS_META[order.status];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          href="/orders"
          className="inline-flex items-center gap-1.5 text-sm font-semibold text-charcoal-soft hover:text-coral"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          All orders
        </Link>
        <Button type="button" variant="secondary" size="sm" onClick={() => void loadOrder()}>
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Refresh status
        </Button>
      </div>

      {cancelSuccess && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-2xl border border-herb/25 bg-herb-soft px-4 py-3 text-sm font-medium text-herb"
        >
          <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
          {cancelSuccess}
        </div>
      )}

      {/* Tracking Card */}
      <Card elevated className="p-6 sm:p-7">
        <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border pb-4">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={meta.tone}>{meta.label}</Badge>
              {order.high_value_confirmed && (
                <Badge tone="saffron">High-value confirmed</Badge>
              )}
            </div>
            <h1 className="mt-2 font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal sm:text-3xl">
              {order.restaurant_name}
            </h1>
            <p className="mt-1 font-mono text-xs text-muted">Order ID: {order.id}</p>
          </div>
          <div className="text-left sm:text-right">
            <p className="text-xs text-muted">Snapshot ETA</p>
            <p className="text-lg font-bold text-charcoal">
              {tracking.eta_minutes} min
            </p>
            <p className="text-xs text-muted">
              Placed {new Date(order.created_at).toLocaleString()}
            </p>
          </div>
        </div>

        <ol className="mt-5 space-y-3" aria-label="Order timeline">
          {tracking.timeline.map((step) => (
            <li key={step.status} className="flex items-start gap-3">
              {step.status === "cancelled" ? (
                <XCircle className="mt-0.5 h-5 w-5 shrink-0 text-berry" aria-hidden="true" />
              ) : step.reached ? (
                <CheckCircle2
                  className={`mt-0.5 h-5 w-5 shrink-0 ${step.current ? "text-coral" : "text-herb"}`}
                  aria-hidden="true"
                />
              ) : (
                <Circle className="mt-0.5 h-5 w-5 shrink-0 text-border-strong" aria-hidden="true" />
              )}
              <div className="flex-1">
                <p
                  className={`text-sm font-semibold ${
                    step.reached ? "text-charcoal" : "text-muted"
                  }`}
                >
                  {step.label}
                  {step.current ? " (Current)" : ""}
                </p>
                {step.timestamp && (
                  <p className="text-xs text-muted">
                    {new Date(step.timestamp).toLocaleString()}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ol>

        {order.cancellation_reason && (
          <p className="mt-4 rounded-xl bg-berry-soft px-4 py-2.5 text-xs text-berry">
            Cancellation reason: {order.cancellation_reason}
          </p>
        )}

        {tracking.can_cancel ? (
          <div className="mt-6 border-t border-border pt-5">
            {cancelError && (
              <p role="alert" className="mb-3 text-sm font-medium text-berry">
                {cancelError}
              </p>
            )}
            {showCancel ? (
              <div className="space-y-3 rounded-2xl border border-berry/25 bg-berry-soft/60 p-4">
                <p className="text-sm font-semibold text-charcoal">
                  Confirm order cancellation
                </p>
                <Input
                  label="Reason (optional)"
                  value={cancelReason}
                  onChange={(e) => setCancelReason(e.target.value)}
                  maxLength={500}
                  disabled={cancelling}
                  placeholder="Optional cancellation note"
                />
                <div className="flex flex-wrap gap-2">
                  <Button
                    type="button"
                    variant="danger"
                    size="sm"
                    loading={cancelling}
                    onClick={handleCancel}
                  >
                    {cancelling ? "Cancelling..." : "Confirm cancel order"}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={cancelling}
                    onClick={() => setShowCancel(false)}
                  >
                    Keep order
                  </Button>
                </div>
              </div>
            ) : (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => setShowCancel(true)}
              >
                Cancel order
              </Button>
            )}
          </div>
        ) : (
          order.status !== "cancelled" && (
            <div className="mt-6 border-t border-border pt-4">
              <p className="text-xs text-muted">
                Cancellation is only available while an order is in Confirmed status.
              </p>
            </div>
          )
        )}
      </Card>

      {/* Immutable Order Receipt */}
      <Card className="p-6 sm:p-7">
        <h2 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
          Order summary (purchase-time snapshot)
        </h2>

        <ul className="mt-4 divide-y divide-border">
          {order.items.map((item, idx) => (
            <li
              key={`${item.dish_id ?? item.dish_name}-${idx}`}
              className="flex items-start justify-between gap-4 py-3 text-sm"
            >
              <div>
                <p className="font-semibold text-charcoal">
                  {item.quantity} × {item.dish_name}
                </p>
                <p className="text-xs text-muted">
                  {formatINR(item.unit_price)} each · {item.veg_type}
                  {item.jain_friendly ? " · Jain" : ""}
                </p>
              </div>
              <span className="font-bold text-charcoal">
                {formatINR(item.line_total)}
              </span>
            </li>
          ))}
        </ul>

        <div className="mt-2 space-y-2 border-t border-border pt-4 text-sm">
          <div className="flex justify-between">
            <span className="text-muted">Subtotal</span>
            <span>{formatINR(order.subtotal)}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted">Delivery fee</span>
            <span>{formatINR(order.delivery_fee)}</span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted">Tax</span>
            <span>{formatINR(order.tax_amount)}</span>
          </div>
          <div className="flex justify-between border-t border-border pt-3 text-base font-bold text-charcoal">
            <span>Total ({order.currency})</span>
            <span>{formatINR(order.total_amount)}</span>
          </div>
        </div>

        {order.delivery_address && (
          <p className="mt-4 text-xs text-muted">
            Delivery address: <span className="font-medium text-charcoal">{order.delivery_address}</span>
          </p>
        )}
      </Card>
    </div>
  );
}
