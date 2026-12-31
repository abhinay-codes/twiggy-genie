import { UtensilsCrossed } from "lucide-react";

export function Footer() {
  return (
    <footer className="border-t border-border bg-sand/60">
      <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-4 px-4 py-8 text-sm text-muted sm:flex-row sm:items-center sm:px-6 lg:px-8">
        <div className="inline-flex items-center gap-2 font-medium text-charcoal">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-coral text-white">
            <UtensilsCrossed className="h-4 w-4" aria-hidden="true" />
          </span>
          Twiggy Genie
        </div>
        <p>
          Smart food ordering with dietary safety, explicit confirmations, and
          transparent totals in INR.
        </p>
      </div>
    </footer>
  );
}
