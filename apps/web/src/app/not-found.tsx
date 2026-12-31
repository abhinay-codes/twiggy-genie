import Link from "next/link";
import { ArrowLeft, UtensilsCrossed } from "lucide-react";

import { Card } from "@/components/ui/card";

export default function NotFound() {
  return (
    <div className="mx-auto flex max-w-lg flex-col items-center px-4 py-24 text-center">
      <Card elevated className="w-full py-10">
        <span className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-coral-soft text-coral">
          <UtensilsCrossed className="h-6 w-6" aria-hidden="true" />
        </span>
        <h1 className="mt-4 font-[family-name:var(--font-display)] text-3xl font-bold text-charcoal">
          Page not found
        </h1>
        <p className="mt-2 text-sm text-muted">
          We couldn&apos;t find that page on Twiggy Genie.
        </p>
        <Link
          href="/"
          className="mt-6 inline-flex h-11 items-center gap-2 rounded-full bg-coral px-5 text-sm font-semibold text-white transition-colors hover:bg-coral-hover"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to home
        </Link>
      </Card>
    </div>
  );
}
