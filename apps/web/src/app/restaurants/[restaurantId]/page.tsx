import Link from "next/link";
import { notFound } from "next/navigation";
import {
  ArrowLeft,
  Clock,
  MapPin,
  Star,
  UtensilsCrossed,
} from "lucide-react";

import { MenuBrowser } from "@/components/catalog/menu-browser";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { backendFetch } from "@/lib/api/backend-client";
import { ApiError } from "@/lib/api/errors";
import { readServerSession } from "@/lib/auth/session";
import {
  catalogIdSchema,
  deriveMenuDefaultsFromProfile,
  formatPriceBand,
} from "@/lib/schemas/catalog";
import type { ProfileResponse, RestaurantDetail } from "@/types/api";

export const dynamic = "force-dynamic";

export default async function RestaurantDetailPage({
  params,
}: {
  params: Promise<{ restaurantId: string }>;
}) {
  const { restaurantId } = await params;
  const parsedId = catalogIdSchema.safeParse(restaurantId);
  if (!parsedId.success) {
    notFound();
  }

  let restaurant: RestaurantDetail;
  try {
    const res = await backendFetch<RestaurantDetail>({
      method: "GET",
      path: `/api/restaurants/${encodeURIComponent(parsedId.data)}`,
      cache: "no-store",
    });
    restaurant = res.data;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  // Optional server-side read of signed-in user's profile to pre-seed browsing defaults only.
  let profile: ProfileResponse | null = null;
  try {
    const session = await readServerSession();
    if (session && session.tokenScope === "api") {
      const profileRes = await backendFetch<ProfileResponse>({
        method: "GET",
        path: `/api/profiles/${encodeURIComponent(session.userId)}`,
        bearerToken: session.accessToken,
        cache: "no-store",
      });
      profile = profileRes.data;
    }
  } catch {
    profile = null;
  }

  const profileDefaults = deriveMenuDefaultsFromProfile(profile);

  return (
    <div className="mx-auto max-w-6xl space-y-8 px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div>
        <Link
          href="/restaurants"
          className="inline-flex items-center gap-1.5 text-sm font-semibold text-charcoal-soft transition-colors hover:text-coral"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          All restaurants
        </Link>
      </div>

      <Card elevated className="overflow-hidden p-0">
        <div className="bg-gradient-to-br from-coral-soft via-saffron-soft to-sand px-6 py-7 sm:px-8">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex items-start gap-4">
              <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-surface text-coral shadow-sm">
                <UtensilsCrossed className="h-7 w-7" aria-hidden="true" />
              </span>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={restaurant.is_open ? "herb" : "neutral"}>
                    {restaurant.is_open ? "Open now" : "Currently closed"}
                  </Badge>
                  <Badge tone="neutral">{restaurant.cuisine}</Badge>
                </div>
                <h1 className="mt-2 font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
                  {restaurant.name}
                </h1>
              </div>
            </div>

            <div className="flex items-center gap-3">
              <span className="inline-flex items-center gap-1.5 rounded-full bg-surface px-3.5 py-1.5 text-sm font-bold text-saffron shadow-sm">
                <Star className="h-4 w-4 fill-current" aria-hidden="true" />
                {restaurant.rating.toFixed(1)}
              </span>
              <span className="rounded-full bg-surface px-3.5 py-1.5 text-sm font-bold text-charcoal shadow-sm">
                {formatPriceBand(restaurant.price_band)}
              </span>
            </div>
          </div>

          <div className="mt-5 flex flex-wrap gap-x-6 gap-y-2 text-sm text-charcoal-soft">
            <span className="inline-flex items-center gap-1.5">
              <MapPin className="h-4 w-4 text-coral" aria-hidden="true" />
              {restaurant.city}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <Clock className="h-4 w-4 text-coral" aria-hidden="true" />
              Hours: {restaurant.open_hours}
            </span>
            <span>{restaurant.dish_count} available dishes</span>
          </div>
        </div>

        {/* Untrusted external catalog text — rendered strictly as plain text, never HTML. */}
        {restaurant.description && (
          <div className="border-t border-border bg-surface px-6 py-4 sm:px-8">
            <p className="text-xs font-semibold uppercase tracking-wider text-muted">
              About this kitchen
            </p>
            <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-charcoal-soft">
              {restaurant.description}
            </p>
          </div>
        )}
      </Card>

      <MenuBrowser
        restaurantId={restaurant.id}
        profileDefaults={profileDefaults}
        hasSignedInProfile={Boolean(profile)}
      />
    </div>
  );
}
