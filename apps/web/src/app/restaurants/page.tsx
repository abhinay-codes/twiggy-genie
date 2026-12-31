import { Suspense } from "react";

import { RestaurantBrowser } from "@/components/catalog/restaurant-browser";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/spinner";
import { backendFetch } from "@/lib/api/backend-client";
import { readServerSession } from "@/lib/auth/session";
import type { ProfileResponse } from "@/types/api";

export const dynamic = "force-dynamic";

export default async function RestaurantsPage() {
  // Optional server-side lookup so signed-in users start on their saved city.
  // Never cached publicly and never modifies the profile.
  let defaultCity: string | undefined;
  try {
    const session = await readServerSession();
    if (session && session.tokenScope === "api") {
      const profileRes = await backendFetch<ProfileResponse>({
        method: "GET",
        path: `/api/profiles/${encodeURIComponent(session.userId)}`,
        bearerToken: session.accessToken,
        cache: "no-store",
      });
      defaultCity = profileRes.data.city || undefined;
    }
  } catch {
    defaultCity = undefined;
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div className="mb-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-coral">
          Discover
        </p>
        <h1 className="mt-1 font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
          Explore restaurants
        </h1>
        <p className="mt-1.5 text-sm text-muted sm:text-base">
          Search active kitchens by city, cuisine, rating, price band, and open
          status.
        </p>
      </div>

      <Suspense
        fallback={
          <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {Array.from({ length: 6 }).map((_, idx) => (
              <Card key={idx} className="overflow-hidden p-0">
                <Skeleton className="h-32 w-full rounded-none" />
                <div className="space-y-3 p-5">
                  <Skeleton className="h-5 w-2/3" />
                  <Skeleton className="h-4 w-1/3" />
                </div>
              </Card>
            ))}
          </div>
        }
      >
        <RestaurantBrowser defaultCity={defaultCity} />
      </Suspense>
    </div>
  );
}
