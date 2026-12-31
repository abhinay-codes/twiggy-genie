"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  RefreshCw,
  Search,
  SlidersHorizontal,
  UtensilsCrossed,
  X,
} from "lucide-react";

import { RestaurantCard } from "@/components/catalog/restaurant-card";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  buildRestaurantQueryString,
  type RestaurantQuery,
} from "@/lib/schemas/catalog";
import type { RestaurantListResponse } from "@/types/api";

const PAGE_SIZE = 12;

export interface RestaurantBrowserProps {
  defaultCity?: string;
}

function readFiltersFromParams(
  params: URLSearchParams,
  defaultCity?: string,
): RestaurantQuery {
  const minRatingRaw = params.get("min_rating");
  const priceBandRaw = params.get("price_band");
  const isOpenRaw = params.get("is_open");
  const offsetRaw = params.get("offset");
  const sortByRaw = params.get("sort_by");
  const sortOrderRaw = params.get("sort_order");

  const minRating = minRatingRaw ? Number(minRatingRaw) : undefined;
  const priceBand = priceBandRaw ? Number(priceBandRaw) : undefined;
  const offset = offsetRaw ? Math.max(0, Number(offsetRaw) || 0) : 0;

  return {
    city: params.get("city") ?? (defaultCity || undefined),
    cuisine: params.get("cuisine") || undefined,
    is_open: isOpenRaw === "true" ? true : undefined,
    min_rating: minRating !== undefined && Number.isFinite(minRating) ? minRating : undefined,
    price_band: priceBand !== undefined && Number.isInteger(priceBand) ? priceBand : undefined,
    q: params.get("q") || undefined,
    sort_by:
      sortByRaw === "name" || sortByRaw === "price_band" || sortByRaw === "rating"
        ? sortByRaw
        : "rating",
    sort_order: sortOrderRaw === "asc" || sortOrderRaw === "desc" ? sortOrderRaw : "desc",
    limit: PAGE_SIZE,
    offset,
  };
}

export function RestaurantBrowser({ defaultCity }: RestaurantBrowserProps) {
  const router = useRouter();
  const searchParams = useSearchParams();

  const initial = readFiltersFromParams(
    new URLSearchParams(searchParams.toString()),
    defaultCity,
  );

  const [city, setCity] = useState(initial.city ?? "");
  const [cuisine, setCuisine] = useState(initial.cuisine ?? "");
  const [searchInput, setSearchInput] = useState(initial.q ?? "");
  const [debouncedQ, setDebouncedQ] = useState(initial.q ?? "");
  const [minRating, setMinRating] = useState(
    initial.min_rating !== undefined ? String(initial.min_rating) : "",
  );
  const [priceBand, setPriceBand] = useState(
    initial.price_band !== undefined ? String(initial.price_band) : "",
  );
  const [openOnly, setOpenOnly] = useState(initial.is_open === true);
  const [sortBy, setSortBy] = useState<"rating" | "name" | "price_band">(initial.sort_by);
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">(initial.sort_order);
  const [offset, setOffset] = useState(initial.offset);

  const [data, setData] = useState<RestaurantListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const reqSeq = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  // Debounce free-text search so typing doesn't spam the backend.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const trimmed = searchInput.trim();
      setDebouncedQ((prev) => {
        if (prev !== trimmed) {
          setOffset(0);
        }
        return trimmed;
      });
    }, 320);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const fetchRestaurants = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const seq = reqSeq.current + 1;
    reqSeq.current = seq;

    const query: Partial<RestaurantQuery> = {
      city: city.trim() || undefined,
      cuisine: cuisine.trim() || undefined,
      q: debouncedQ || undefined,
      is_open: openOnly ? true : undefined,
      min_rating: minRating ? Number(minRating) : undefined,
      price_band: priceBand ? Number(priceBand) : undefined,
      sort_by: sortBy,
      sort_order: sortOrder,
      limit: PAGE_SIZE,
      offset,
    };

    const qs = buildRestaurantQueryString(query);
    router.replace(qs ? `/restaurants?${qs}` : "/restaurants", { scroll: false });

    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<RestaurantListResponse>(
        qs ? `/api/restaurants?${qs}` : "/api/restaurants",
        { cache: "default", signal: controller.signal },
      );
      if (reqSeq.current === seq && !controller.signal.aborted) {
        setData(res.data);
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      if (reqSeq.current === seq) {
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to load restaurants right now.",
        );
      }
    } finally {
      if (reqSeq.current === seq && !controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [city, cuisine, debouncedQ, openOnly, minRating, priceBand, sortBy, sortOrder, offset, router]);

  useEffect(() => {
    void fetchRestaurants();
    return () => {
      abortRef.current?.abort();
    };
  }, [fetchRestaurants]);

  function clearFilters() {
    setCity("");
    setCuisine("");
    setSearchInput("");
    setDebouncedQ("");
    setMinRating("");
    setPriceBand("");
    setOpenOnly(false);
    setSortBy("rating");
    setSortOrder("desc");
    setOffset(0);
  }

  const total = data?.total ?? 0;
  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(total, offset + PAGE_SIZE);
  const hasActiveFilters = Boolean(
    city.trim() || cuisine.trim() || debouncedQ || minRating || priceBand || openOnly,
  );

  return (
    <div className="space-y-6">
      {/* Search + Sort Bar */}
      <Card className="p-4 sm:p-5">
        <div className="flex flex-col gap-3 md:flex-row md:items-end">
          <div className="relative flex-1">
            <Input
              label="Search restaurants"
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search by restaurant name or cuisine..."
              className="pl-10"
            />
            <Search
              className="pointer-events-none absolute bottom-3 left-3.5 h-4 w-4 text-muted"
              aria-hidden="true"
            />
          </div>

          <div className="grid grid-cols-2 gap-3 sm:flex sm:items-end">
            <label className="flex flex-col gap-1.5 text-sm font-medium text-charcoal">
              Sort by
              <select
                value={`${sortBy}:${sortOrder}`}
                onChange={(e) => {
                  const [nextBy, nextOrder] = e.target.value.split(":");
                  if (nextBy === "rating" || nextBy === "name" || nextBy === "price_band") {
                    setSortBy(nextBy);
                  }
                  if (nextOrder === "asc" || nextOrder === "desc") {
                    setSortOrder(nextOrder);
                  }
                  setOffset(0);
                }}
                className="h-11 rounded-xl border border-border bg-surface px-3 text-sm text-charcoal focus-visible:border-coral"
              >
                <option value="rating:desc">Highest rated</option>
                <option value="rating:asc">Lowest rated</option>
                <option value="name:asc">Name (A–Z)</option>
                <option value="name:desc">Name (Z–A)</option>
                <option value="price_band:asc">Price: low to high</option>
                <option value="price_band:desc">Price: high to low</option>
              </select>
            </label>

            <Button
              type="button"
              variant={filtersOpen ? "primary" : "secondary"}
              onClick={() => setFiltersOpen((prev) => !prev)}
              className="h-11"
            >
              <SlidersHorizontal className="h-4 w-4" aria-hidden="true" />
              Filters
            </Button>
          </div>
        </div>

        {/* Expandable Filter Panel */}
        {filtersOpen && (
          <div className="mt-4 grid gap-4 border-t border-border pt-4 sm:grid-cols-2 lg:grid-cols-4">
            <Input
              label="City"
              type="text"
              value={city}
              onChange={(e) => {
                setCity(e.target.value);
                setOffset(0);
              }}
              placeholder="e.g. Bengaluru"
            />
            <Input
              label="Cuisine"
              type="text"
              value={cuisine}
              onChange={(e) => {
                setCuisine(e.target.value);
                setOffset(0);
              }}
              placeholder="e.g. South Indian"
            />
            <label className="flex flex-col gap-1.5 text-sm font-medium text-charcoal">
              Minimum rating
              <select
                value={minRating}
                onChange={(e) => {
                  setMinRating(e.target.value);
                  setOffset(0);
                }}
                className="h-11 rounded-xl border border-border bg-surface px-3 text-sm text-charcoal focus-visible:border-coral"
              >
                <option value="">Any rating</option>
                <option value="4.5">4.5+</option>
                <option value="4.0">4.0+</option>
                <option value="3.5">3.5+</option>
                <option value="3.0">3.0+</option>
              </select>
            </label>
            <label className="flex flex-col gap-1.5 text-sm font-medium text-charcoal">
              Price band
              <select
                value={priceBand}
                onChange={(e) => {
                  setPriceBand(e.target.value);
                  setOffset(0);
                }}
                className="h-11 rounded-xl border border-border bg-surface px-3 text-sm text-charcoal focus-visible:border-coral"
              >
                <option value="">Any price</option>
                <option value="1">₹ (Budget)</option>
                <option value="2">₹₹ (Moderate)</option>
                <option value="3">₹₹₹ (Upscale)</option>
                <option value="4">₹₹₹₹ (Premium)</option>
              </select>
            </label>

            <div className="flex items-center justify-between gap-3 sm:col-span-2 lg:col-span-4">
              <label className="inline-flex cursor-pointer items-center gap-2 text-sm font-medium text-charcoal">
                <input
                  type="checkbox"
                  checked={openOnly}
                  onChange={(e) => {
                    setOpenOnly(e.target.checked);
                    setOffset(0);
                  }}
                  className="h-4 w-4 rounded border-border accent-coral"
                />
                Open restaurants only
              </label>

              {hasActiveFilters && (
                <Button type="button" variant="ghost" size="sm" onClick={clearFilters}>
                  <X className="h-4 w-4" aria-hidden="true" />
                  Clear all filters
                </Button>
              )}
            </div>
          </div>
        )}
      </Card>

      {/* Summary line */}
      {!loading && !error && data && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted">
          <p>
            {total === 0
              ? "No active restaurants matched your filters."
              : `Showing ${pageStart}–${pageEnd} of ${total} restaurants`}
            {city.trim() ? ` in ${city.trim()}` : ""}
          </p>
          {hasActiveFilters && !filtersOpen && (
            <button
              type="button"
              onClick={clearFilters}
              className="font-semibold text-coral hover:underline"
            >
              Clear filters
            </button>
          )}
        </div>
      )}

      {/* Results / Loading / Error / Empty */}
      {error ? (
        <Card className="p-8 text-center">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-berry-soft text-berry">
            <AlertCircle className="h-6 w-6" aria-hidden="true" />
          </span>
          <h2 className="mt-4 font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
            Couldn&apos;t load restaurants
          </h2>
          <p className="mt-1.5 text-sm text-muted">{error}</p>
          <div className="mt-5 flex justify-center">
            <Button onClick={() => void fetchRestaurants()}>
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              Retry
            </Button>
          </div>
        </Card>
      ) : loading ? (
        <div
          className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3"
          aria-busy="true"
          aria-label="Loading restaurants"
        >
          {Array.from({ length: 6 }).map((_, idx) => (
            <Card key={idx} className="overflow-hidden p-0">
              <Skeleton className="h-32 w-full rounded-none" />
              <div className="space-y-3 p-5">
                <Skeleton className="h-5 w-2/3" />
                <Skeleton className="h-4 w-1/3" />
                <Skeleton className="h-4 w-full" />
              </div>
            </Card>
          ))}
        </div>
      ) : data && data.items.length === 0 ? (
        <Card className="p-10 text-center">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-sand text-muted">
            <UtensilsCrossed className="h-6 w-6" aria-hidden="true" />
          </span>
          <h2 className="mt-4 font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
            No restaurants found
          </h2>
          <p className="mt-1.5 text-sm text-muted">
            Try clearing a filter or broadening your search term.
          </p>
          {hasActiveFilters && (
            <div className="mt-5 flex justify-center">
              <Button variant="secondary" onClick={clearFilters}>
                Clear all filters
              </Button>
            </div>
          )}
        </Card>
      ) : (
        <>
          <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {data?.items.map((restaurant) => (
              <RestaurantCard key={restaurant.id} restaurant={restaurant} />
            ))}
          </div>

          {total > PAGE_SIZE && (
            <div className="flex items-center justify-between border-t border-border pt-5">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={offset <= 0}
                onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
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
                onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
              >
                Next
                <ChevronRight className="h-4 w-4" aria-hidden="true" />
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
