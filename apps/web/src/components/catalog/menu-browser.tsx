"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Info,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";

import { AllergenSelector } from "@/components/auth/allergen-selector";
import { DishCard } from "@/components/catalog/dish-card";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  buildMenuQueryString,
  type MenuQuery,
  type ProfileMenuDefaults,
} from "@/lib/schemas/catalog";
import type { MenuListResponse, VegType } from "@/types/api";

const PAGE_SIZE = 20;

export interface MenuBrowserProps {
  restaurantId: string;
  profileDefaults: ProfileMenuDefaults;
  hasSignedInProfile: boolean;
}

export function MenuBrowser({
  restaurantId,
  profileDefaults,
  hasSignedInProfile,
}: MenuBrowserProps) {
  const [vegType, setVegType] = useState<VegType | "">(
    profileDefaults.veg_type ?? "",
  );
  const [jainFriendly, setJainFriendly] = useState(
    profileDefaults.jain_friendly === true,
  );
  const [excludeAllergens, setExcludeAllergens] = useState<string[]>(
    profileDefaults.exclude_allergen,
  );
  const [minSpice, setMinSpice] = useState("");
  const [maxSpice, setMaxSpice] = useState("");
  const [minPrice, setMinPrice] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [sortBy, setSortBy] = useState<
    "rating" | "price" | "prep_minutes" | "spice_level" | "name"
  >("rating");
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc");
  const [offset, setOffset] = useState(0);
  const [filtersOpen, setFiltersOpen] = useState(false);

  const [data, setData] = useState<MenuListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const reqSeq = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const trimmed = searchInput.trim();
      setDebouncedQ((prev) => {
        if (prev !== trimmed) setOffset(0);
        return trimmed;
      });
    }, 320);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const fetchMenu = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const seq = reqSeq.current + 1;
    reqSeq.current = seq;

    const query: Partial<MenuQuery> = {
      veg_type: vegType || undefined,
      jain_friendly: jainFriendly ? true : undefined,
      exclude_allergen: excludeAllergens,
      min_spice: minSpice !== "" ? Number(minSpice) : undefined,
      max_spice: maxSpice !== "" ? Number(maxSpice) : undefined,
      min_price: minPrice !== "" ? Number(minPrice) : undefined,
      max_price: maxPrice !== "" ? Number(maxPrice) : undefined,
      q: debouncedQ || undefined,
      sort_by: sortBy,
      sort_order: sortOrder,
      limit: PAGE_SIZE,
      offset,
    };

    const qs = buildMenuQueryString(query);
    const base = `/api/restaurants/${encodeURIComponent(restaurantId)}/menu`;

    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<MenuListResponse>(qs ? `${base}?${qs}` : base, {
        cache: "default",
        signal: controller.signal,
      });
      if (reqSeq.current === seq && !controller.signal.aborted) {
        setData(res.data);
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      if (reqSeq.current === seq) {
        setError(
          err instanceof ApiError ? err.message : "Unable to load this menu.",
        );
      }
    } finally {
      if (reqSeq.current === seq && !controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [
    restaurantId,
    vegType,
    jainFriendly,
    excludeAllergens,
    minSpice,
    maxSpice,
    minPrice,
    maxPrice,
    debouncedQ,
    sortBy,
    sortOrder,
    offset,
  ]);

  useEffect(() => {
    void fetchMenu();
    return () => {
      abortRef.current?.abort();
    };
  }, [fetchMenu]);

  function clearFilters() {
    setVegType("");
    setJainFriendly(false);
    setExcludeAllergens([]);
    setMinSpice("");
    setMaxSpice("");
    setMinPrice("");
    setMaxPrice("");
    setSearchInput("");
    setDebouncedQ("");
    setSortBy("rating");
    setSortOrder("desc");
    setOffset(0);
  }

  const total = data?.total ?? 0;
  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(total, offset + PAGE_SIZE);
  const hasFilters = Boolean(
    vegType ||
      jainFriendly ||
      excludeAllergens.length > 0 ||
      minSpice !== "" ||
      maxSpice !== "" ||
      minPrice !== "" ||
      maxPrice !== "" ||
      debouncedQ,
  );

  return (
    <section aria-label="Restaurant menu" className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
            Menu
          </h2>
          <p className="text-sm text-muted">
            Filtering is for browsing convenience only — backend checks enforce
            diet and allergen safety on cart and order operations.
          </p>
        </div>
      </div>

      {hasSignedInProfile && (
        <div className="flex items-start gap-2.5 rounded-2xl border border-herb/25 bg-herb-soft/70 px-4 py-3 text-sm text-charcoal-soft">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-herb" aria-hidden="true" />
          <p>
            {profileDefaults.notice ??
              "Browsing defaults were pre-applied from your saved dietary profile. Changing filters here never modifies your saved profile."}
          </p>
        </div>
      )}

      <Card className="p-4 sm:p-5">
        <div className="flex flex-col gap-3 md:flex-row md:items-end">
          <div className="relative flex-1">
            <Input
              label="Search dishes"
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search this restaurant's menu..."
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
                  const [by, order] = e.target.value.split(":");
                  if (
                    by === "rating" ||
                    by === "price" ||
                    by === "prep_minutes" ||
                    by === "spice_level" ||
                    by === "name"
                  ) {
                    setSortBy(by);
                  }
                  if (order === "asc" || order === "desc") {
                    setSortOrder(order);
                  }
                  setOffset(0);
                }}
                className="h-11 rounded-xl border border-border bg-surface px-3 text-sm text-charcoal focus-visible:border-coral"
              >
                <option value="rating:desc">Highest rated</option>
                <option value="price:asc">Price: low to high</option>
                <option value="price:desc">Price: high to low</option>
                <option value="prep_minutes:asc">Fastest prep</option>
                <option value="spice_level:asc">Mildest first</option>
                <option value="spice_level:desc">Spiciest first</option>
                <option value="name:asc">Name (A–Z)</option>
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

        {filtersOpen && (
          <div className="mt-4 space-y-4 border-t border-border pt-4">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
              <label className="flex flex-col gap-1.5 text-sm font-medium text-charcoal">
                Dietary category
                <select
                  value={vegType}
                  onChange={(e) => {
                    const val = e.target.value;
                    setVegType(
                      val === "veg" || val === "egg" || val === "nonveg" ? val : "",
                    );
                    setOffset(0);
                  }}
                  className="h-11 rounded-xl border border-border bg-surface px-3 text-sm text-charcoal focus-visible:border-coral"
                >
                  <option value="">All categories</option>
                  <option value="veg">Veg</option>
                  <option value="egg">Egg</option>
                  <option value="nonveg">Non-veg</option>
                </select>
              </label>

              <Input
                label="Min spice (0–5)"
                type="number"
                min="0"
                max="5"
                value={minSpice}
                onChange={(e) => {
                  setMinSpice(e.target.value);
                  setOffset(0);
                }}
                placeholder="0"
              />
              <Input
                label="Max spice (0–5)"
                type="number"
                min="0"
                max="5"
                value={maxSpice}
                onChange={(e) => {
                  setMaxSpice(e.target.value);
                  setOffset(0);
                }}
                placeholder="5"
              />
              <Input
                label="Min price (INR)"
                type="number"
                min="1"
                step="0.01"
                value={minPrice}
                onChange={(e) => {
                  setMinPrice(e.target.value);
                  setOffset(0);
                }}
                placeholder="Any"
              />
              <Input
                label="Max price (INR)"
                type="number"
                min="1"
                step="0.01"
                value={maxPrice}
                onChange={(e) => {
                  setMaxPrice(e.target.value);
                  setOffset(0);
                }}
                placeholder="Any"
              />
            </div>

            <label className="inline-flex cursor-pointer items-center gap-2 text-sm font-medium text-charcoal">
              <input
                type="checkbox"
                checked={jainFriendly}
                onChange={(e) => {
                  setJainFriendly(e.target.checked);
                  setOffset(0);
                }}
                className="h-4 w-4 rounded border-border accent-coral"
              />
              Jain-friendly dishes only
              <span className="text-xs font-normal text-muted">
                (does not imply allergen-free)
              </span>
            </label>

            <AllergenSelector
              value={excludeAllergens}
              onChange={(next) => {
                setExcludeAllergens(next);
                setOffset(0);
              }}
            />

            {hasFilters && (
              <div className="flex justify-end">
                <Button type="button" variant="ghost" size="sm" onClick={clearFilters}>
                  <X className="h-4 w-4" aria-hidden="true" />
                  Clear menu filters
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>

      {!loading && !error && data && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted">
          <p>
            {total === 0
              ? "No available dishes matched your filters."
              : `Showing ${pageStart}–${pageEnd} of ${total} available dishes`}
          </p>
          {hasFilters && !filtersOpen && (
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

      {error ? (
        <Card className="p-8 text-center">
          <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-berry-soft text-berry">
            <AlertCircle className="h-6 w-6" aria-hidden="true" />
          </span>
          <h3 className="mt-4 font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
            Couldn&apos;t load menu
          </h3>
          <p className="mt-1.5 text-sm text-muted">{error}</p>
          <div className="mt-5 flex justify-center">
            <Button onClick={() => void fetchMenu()}>
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              Retry
            </Button>
          </div>
        </Card>
      ) : loading ? (
        <div className="grid gap-4 sm:grid-cols-2" aria-busy="true" aria-label="Loading menu">
          {Array.from({ length: 4 }).map((_, idx) => (
            <Card key={idx} className="space-y-3 p-5">
              <Skeleton className="h-5 w-20" />
              <Skeleton className="h-5 w-3/4" />
              <Skeleton className="h-4 w-1/2" />
            </Card>
          ))}
        </div>
      ) : data && data.items.length === 0 ? (
        <Card className="p-10 text-center">
          <h3 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
            No matching dishes
          </h3>
          <p className="mt-1.5 text-sm text-muted">
            Adjust or clear your filters to browse more dishes from this kitchen.
          </p>
          {hasFilters && (
            <div className="mt-5 flex justify-center">
              <Button variant="secondary" onClick={clearFilters}>
                Clear menu filters
              </Button>
            </div>
          )}
        </Card>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2">
            {data?.items.map((dish) => (
              <DishCard key={dish.id} dish={dish} />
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
    </section>
  );
}
