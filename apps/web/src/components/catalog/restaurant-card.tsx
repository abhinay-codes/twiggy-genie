import Link from "next/link";
import { Clock, MapPin, Star, UtensilsCrossed } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { formatPriceBand } from "@/lib/schemas/catalog";
import type { RestaurantSummary } from "@/types/api";

const BANNER_GRADIENTS = [
  "from-coral-soft via-saffron-soft to-sand",
  "from-herb-soft via-cream to-sand",
  "from-saffron-soft via-coral-soft to-sand-deep/60",
  "from-sand via-coral-soft/70 to-cream",
] as const;

function pickBannerGradient(id: string): string {
  let hash = 0;
  for (let i = 0; i < id.length; i += 1) {
    hash = (hash * 31 + id.charCodeAt(i)) % BANNER_GRADIENTS.length;
  }
  return BANNER_GRADIENTS[Math.abs(hash)] ?? BANNER_GRADIENTS[0];
}

export function RestaurantCard({ restaurant }: { restaurant: RestaurantSummary }) {
  const gradient = pickBannerGradient(restaurant.id);

  return (
    <Link
      href={`/restaurants/${encodeURIComponent(restaurant.id)}`}
      className="group block rounded-2xl focus-visible:outline-coral"
    >
      <Card interactive className="flex h-full flex-col overflow-hidden p-0">
        {/* Consistent illustrated placeholder banner (backend provides no image URLs) */}
        <div
          className={`relative flex h-32 items-end justify-between bg-gradient-to-br ${gradient} p-4`}
        >
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-surface/90 text-coral shadow-sm transition-transform duration-200 group-hover:scale-105">
            <UtensilsCrossed className="h-5 w-5" aria-hidden="true" />
          </span>
          <Badge tone={restaurant.is_open ? "herb" : "neutral"}>
            <span
              aria-hidden="true"
              className={`h-1.5 w-1.5 rounded-full ${
                restaurant.is_open ? "bg-herb" : "bg-muted"
              }`}
            />
            {restaurant.is_open ? "Open" : "Closed"}
          </Badge>
        </div>

        <div className="flex flex-1 flex-col gap-3 p-5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 className="truncate text-lg font-bold text-charcoal group-hover:text-coral transition-colors">
                {restaurant.name}
              </h2>
              <p className="text-sm font-medium text-muted">{restaurant.cuisine}</p>
            </div>
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-saffron-soft px-2.5 py-1 text-xs font-bold text-saffron">
              <Star className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
              {restaurant.rating.toFixed(1)}
            </span>
          </div>

          <div className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-muted">
            <span className="inline-flex items-center gap-1">
              <MapPin className="h-3.5 w-3.5 text-coral/80" aria-hidden="true" />
              {restaurant.city}
            </span>
            <span className="inline-flex items-center gap-1">
              <Clock className="h-3.5 w-3.5" aria-hidden="true" />
              {restaurant.open_hours}
            </span>
            <span className="font-semibold text-charcoal">
              {formatPriceBand(restaurant.price_band)}
            </span>
          </div>
        </div>
      </Card>
    </Link>
  );
}
