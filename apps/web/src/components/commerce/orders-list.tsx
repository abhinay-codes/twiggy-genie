"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  RefreshCw,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { ORDER_STATUS_META } from "@/lib/schemas/commerce";
import { formatINR } from "@/lib/utils";
import type { OrderListResponse } from "@/types/api";

const PAGE_SIZE = 10;

export function OrdersList() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [data, setData] = useState<OrderListResponse | null>(null);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<OrderListResponse>(
        `/api/orders?limit=${PAGE_SIZE}&offset=${offset}`,
      );
      setData(res.data);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setSessionInfo(null);
          router.replace("/login?next=/orders");
          return;
        }
        setError(err.message);
      } else {
        setError("Unable to load your order history right now.");
      }
    } finally {
      setLoading(false);
    }
  }, [offset, router, setSessionInfo]);

  useEffect(() => {
    void loadOrders();
  }, [loadOrders]);

  if (loading) {
    return (
      <div className="space-y-4" aria-busy="true" aria-label="Loading orders">
        {Array.from({ length: 3 }).map((_, idx) => (
          <Card key={idx} className="space-y-2 p-5">
            <Skeleton className="h-5 w-48" />
            <Skeleton className="h-4 w-72" />
          </Card>
        ))}
      </div>
    );
  }

  if (error) {
    return (
      <Card className="p-8 text-center">
        <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-berry-soft text-berry">
          <AlertCircle className="h-6 w-6" aria-hidden="true" />
        </span>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
          Couldn&apos;t load orders
        </h2>
        <p className="mt-1.5 text-sm text-muted">{error}</p>
        <div className="mt-5 flex justify-center">
          <Button onClick={() => void loadOrders()}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            Retry
          </Button>
        </div>
      </Card>
    );
  }

  if (!data || data.items.length === 0) {
    return (
      <Card className="p-10 text-center">
        <span className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-sand text-muted">
          <ClipboardList className="h-7 w-7" aria-hidden="true" />
        </span>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
          No orders yet
        </h2>
        <p className="mt-1.5 text-sm text-muted">
          Once you confirm an order, it will appear here with full tracking and
          receipt details.
        </p>
        <div className="mt-6 flex justify-center">
          <Link
            href="/restaurants"
            className="inline-flex h-11 items-center gap-2 rounded-full bg-coral px-5 text-sm font-semibold text-white hover:bg-coral-hover"
          >
            Explore restaurants
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        </div>
      </Card>
    );
  }

  const total = data.total;
  return (
    <div className="space-y-4">
      {data.items.map((order) => {
        const meta = ORDER_STATUS_META[order.status];
        const qtyCount = order.items.reduce((s, i) => s + i.quantity, 0);
        return (
          <Link
            key={order.id}
            href={`/orders/${encodeURIComponent(order.id)}`}
            className="group block rounded-2xl focus-visible:outline-coral"
          >
            <Card interactive className="flex flex-col gap-3 p-5 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={meta.tone}>{meta.label}</Badge>
                  <span className="font-mono text-xs text-muted">
                    {order.id.slice(0, 8)}…
                  </span>
                </div>
                <h2 className="text-lg font-bold text-charcoal transition-colors group-hover:text-coral">
                  {order.restaurant_name}
                </h2>
                <p className="text-xs text-muted">
                  {new Date(order.created_at).toLocaleString()} · {qtyCount}{" "}
                  item{qtyCount === 1 ? "" : "s"}
                </p>
              </div>
              <div className="flex items-center justify-between gap-4 sm:justify-end">
                <p className="text-lg font-bold text-charcoal">
                  {formatINR(order.total_amount)}
                </p>
                <ArrowRight
                  className="h-4 w-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-coral"
                  aria-hidden="true"
                />
              </div>
            </Card>
          </Link>
        );
      })}

      {total > PAGE_SIZE && (
        <div className="flex items-center justify-between border-t border-border pt-5">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={offset <= 0}
            onClick={() => setOffset((p) => Math.max(0, p - PAGE_SIZE))}
          >
            <ChevronLeft className="h-4 w-4" aria-hidden="true" />
            Previous
          </Button>
          <span className="text-sm text-muted">
            Page {Math.floor(offset / PAGE_SIZE) + 1} of{" "}
            {Math.ceil(total / PAGE_SIZE)}
          </span>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={offset + PAGE_SIZE >= total}
            onClick={() => setOffset((p) => p + PAGE_SIZE)}
          >
            Next
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
      )}
    </div>
  );
}
