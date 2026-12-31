import Link from "next/link";
import { notFound } from "next/navigation";
import {
  ArrowLeft,
  Clock,
  Flame,
  Leaf,
  MapPin,
  ShieldAlert,
  Star,
  UtensilsCrossed,
} from "lucide-react";

import { AddToCartControl } from "@/components/commerce/add-to-cart-control";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { backendFetch } from "@/lib/api/backend-client";
import { ApiError } from "@/lib/api/errors";
import {
  catalogIdSchema,
  SPICE_LABELS,
  VEG_TYPE_META,
} from "@/lib/schemas/catalog";
import { formatINR } from "@/lib/utils";
import type { DishDetail } from "@/types/api";

export const dynamic = "force-dynamic";

export default async function DishDetailPage({
  params,
}: {
  params: Promise<{ dishId: string }>;
}) {
  const { dishId } = await params;
  const parsedId = catalogIdSchema.safeParse(dishId);
  if (!parsedId.success) {
    notFound();
  }

  let dish: DishDetail;
  try {
    const res = await backendFetch<DishDetail>({
      method: "GET",
      path: `/api/dishes/${encodeURIComponent(parsedId.data)}`,
      cache: "no-store",
    });
    dish = res.data;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      notFound();
    }
    throw error;
  }

  const vegMeta = VEG_TYPE_META[dish.veg_type];
  const spiceLabel = SPICE_LABELS[dish.spice_level] ?? `Level ${dish.spice_level}`;

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div>
        <Link
          href={`/restaurants/${encodeURIComponent(dish.restaurant_id)}`}
          className="inline-flex items-center gap-1.5 text-sm font-semibold text-charcoal-soft transition-colors hover:text-coral"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to {dish.restaurant_name} menu
        </Link>
      </div>

      <Card elevated className="overflow-hidden p-0">
        <div className="bg-gradient-to-br from-coral-soft via-cream to-sand px-6 py-8 sm:px-8">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={vegMeta.tone}>{vegMeta.label}</Badge>
            {dish.jain_friendly && (
              <Badge tone="herb">
                <Leaf className="h-3.5 w-3.5" aria-hidden="true" />
                Jain-friendly
              </Badge>
            )}
            <Badge tone={dish.restaurant_is_open ? "herb" : "neutral"}>
              {dish.restaurant_is_open ? "Restaurant open" : "Restaurant closed"}
            </Badge>
          </div>

          <div className="mt-4 flex flex-wrap items-start justify-between gap-4">
            <h1 className="font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
              {dish.name}
            </h1>
            <p className="font-[family-name:var(--font-display)] text-2xl font-bold text-coral sm:text-3xl">
              {formatINR(dish.price)}
            </p>
          </div>

          <p className="mt-2 inline-flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-charcoal-soft">
            <span className="inline-flex items-center gap-1.5 font-medium">
              <UtensilsCrossed className="h-4 w-4 text-coral" aria-hidden="true" />
              {dish.restaurant_name}
            </span>
            <span className="inline-flex items-center gap-1">
              <MapPin className="h-4 w-4" aria-hidden="true" />
              {dish.restaurant_city}
            </span>
          </p>
        </div>

        <div className="space-y-6 p-6 sm:p-8">
          <div className="grid gap-4 sm:grid-cols-3">
            <div className="rounded-2xl bg-sand/70 p-4">
              <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                Rating
              </p>
              <p className="mt-1 inline-flex items-center gap-1.5 text-lg font-bold text-charcoal">
                <Star className="h-4 w-4 fill-saffron text-saffron" aria-hidden="true" />
                {dish.rating.toFixed(1)}
              </p>
            </div>
            <div className="rounded-2xl bg-sand/70 p-4">
              <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                Spice level
              </p>
              <p className="mt-1 inline-flex items-center gap-1.5 text-lg font-bold text-charcoal">
                <Flame className="h-4 w-4 text-coral" aria-hidden="true" />
                {spiceLabel} ({dish.spice_level}/5)
              </p>
            </div>
            <div className="rounded-2xl bg-sand/70 p-4">
              <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                Prep time
              </p>
              <p className="mt-1 inline-flex items-center gap-1.5 text-lg font-bold text-charcoal">
                <Clock className="h-4 w-4 text-charcoal-soft" aria-hidden="true" />
                {dish.prep_minutes} min
              </p>
            </div>
          </div>

          <div className="rounded-2xl border border-border bg-surface p-5">
            <div className="flex items-center gap-2 text-sm font-bold text-charcoal">
              <ShieldAlert className="h-4 w-4 text-saffron" aria-hidden="true" />
              Allergen information
            </div>
            {dish.allergens.length > 0 ? (
              <div className="mt-3 flex flex-wrap gap-2">
                {dish.allergens.map((code) => (
                  <Badge key={code} tone="saffron">
                    {code.replace("_", " ")}
                  </Badge>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-sm text-muted">
                No allergens are listed for this dish in the catalog record.
                Always confirm severe allergy requirements directly with the
                restaurant.
              </p>
            )}
            {dish.jain_friendly && (
              <p className="mt-3 text-xs font-medium text-herb">
                Note: Jain-friendly does not imply allergen-free.
              </p>
            )}
          </div>

          <div className="space-y-4 border-t border-border pt-5">
            <AddToCartControl
              dishId={dish.id}
              dishName={dish.name}
              restaurantIsOpen={dish.restaurant_is_open}
            />
            <Link
              href={`/restaurants/${encodeURIComponent(dish.restaurant_id)}`}
              className="inline-flex h-10 items-center gap-2 rounded-full border border-border-strong bg-surface px-4 text-sm font-semibold text-charcoal transition-colors hover:bg-sand"
            >
              <ArrowLeft className="h-4 w-4" aria-hidden="true" />
              Return to menu
            </Link>
          </div>
        </div>
      </Card>
    </div>
  );
}
