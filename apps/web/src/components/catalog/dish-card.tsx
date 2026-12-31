import Link from "next/link";
import { Clock, Flame, Leaf, ShieldAlert, Star } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { SPICE_LABELS, VEG_TYPE_META } from "@/lib/schemas/catalog";
import { formatINR } from "@/lib/utils";
import type { DishItem } from "@/types/api";

export function DishCard({ dish }: { dish: DishItem }) {
  const vegMeta = VEG_TYPE_META[dish.veg_type];
  const spiceLabel = SPICE_LABELS[dish.spice_level] ?? `Level ${dish.spice_level}`;

  return (
    <Link
      href={`/dishes/${encodeURIComponent(dish.id)}`}
      className="group block rounded-2xl focus-visible:outline-coral"
    >
      <Card interactive className="flex h-full flex-col gap-3 p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge tone={vegMeta.tone}>{vegMeta.label}</Badge>
              {dish.jain_friendly && (
                <Badge tone="herb">
                  <Leaf className="h-3 w-3" aria-hidden="true" />
                  Jain
                </Badge>
              )}
            </div>
            <h3 className="text-base font-bold text-charcoal transition-colors group-hover:text-coral">
              {dish.name}
            </h3>
          </div>
          <p className="shrink-0 text-base font-bold text-charcoal">
            {formatINR(dish.price)}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted">
          <span className="inline-flex items-center gap-1 font-medium text-saffron">
            <Star className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
            {dish.rating.toFixed(1)}
          </span>
          <span className="inline-flex items-center gap-1">
            <Flame className="h-3.5 w-3.5 text-coral/80" aria-hidden="true" />
            {spiceLabel} ({dish.spice_level}/5)
          </span>
          <span className="inline-flex items-center gap-1">
            <Clock className="h-3.5 w-3.5" aria-hidden="true" />
            {dish.prep_minutes} min
          </span>
        </div>

        <div className="mt-auto border-t border-border pt-3">
          {dish.allergens.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="inline-flex items-center gap-1 font-medium text-charcoal-soft">
                <ShieldAlert className="h-3.5 w-3.5 text-saffron" aria-hidden="true" />
                Contains:
              </span>
              {dish.allergens.map((code) => (
                <Badge key={code} tone="saffron" className="px-2 py-0.5 text-[11px]">
                  {code.replace("_", " ")}
                </Badge>
              ))}
            </div>
          ) : (
            <p className="text-xs text-muted">
              No listed allergens in catalog record.
            </p>
          )}
        </div>
      </Card>
    </Link>
  );
}
