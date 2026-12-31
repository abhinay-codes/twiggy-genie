import Link from "next/link";
import {
  ArrowRight,
  CheckCircle2,
  Leaf,
  LockKeyhole,
  MessageSquareHeart,
  ReceiptIndianRupee,
  ShieldCheck,
  Sparkles,
  UtensilsCrossed,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

const STEPS = [
  {
    step: "01",
    title: "Tell Genie your taste",
    description:
      "Share your city, cravings, spice comfort, or dietary profile—from vegetarian and Jain to allergen exclusions.",
    icon: MessageSquareHeart,
  },
  {
    step: "02",
    title: "Review a verified preview",
    description:
      "Every dish, price, ETA, and budget check is calculated live from the kitchen menu before anything is placed.",
    icon: ReceiptIndianRupee,
  },
  {
    step: "03",
    title: "Confirm only when ready",
    description:
      "Orders are never placed silently. High-value orders carry an extra confirmation step for complete peace of mind.",
    icon: CheckCircle2,
  },
] as const;

const SAFETY_PILLS = [
  { label: "Veg, Jain & Eggetarian", icon: Leaf, tone: "herb" as const },
  { label: "Allergen exclusions", icon: ShieldCheck, tone: "saffron" as const },
  { label: "Explicit order confirmation", icon: LockKeyhole, tone: "coral" as const },
] as const;

export default function HomePage() {
  return (
    <div className="mx-auto max-w-6xl px-4 pb-20 pt-10 sm:px-6 sm:pt-14 lg:px-8">
      {/* Hero */}
      <section className="grid items-center gap-10 lg:grid-cols-12 lg:gap-12">
        <div className="lg:col-span-7">
          <Badge tone="coral" className="mb-5">
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            Thoughtful AI Food Ordering
          </Badge>
          <h1 className="font-[family-name:var(--font-display)] text-4xl font-bold leading-[1.08] tracking-tight text-charcoal sm:text-5xl lg:text-6xl">
            Crave it. Say it.{" "}
            <span className="text-coral">Order with confidence.</span>
          </h1>
          <p className="mt-5 max-w-xl text-base leading-relaxed text-muted sm:text-lg">
            Twiggy Genie pairs warm, effortless food discovery with strict
            dietary checks, live transparent pricing in INR, and explicit
            confirmation before every single order.
          </p>

          <div className="mt-8 flex flex-wrap items-center gap-3">
            <Link
              href="/restaurants"
              className="inline-flex h-12 items-center justify-center gap-2 rounded-full bg-coral px-6 text-base font-semibold text-white shadow-sm transition-colors hover:bg-coral-hover"
            >
              Browse restaurants
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Link>
            <Link
              href="/chat"
              className="inline-flex h-12 items-center justify-center gap-2 rounded-full border border-border-strong bg-surface px-6 text-base font-semibold text-charcoal transition-colors hover:bg-sand"
            >
              <Sparkles className="h-4 w-4 text-coral" aria-hidden="true" />
              Try Genie Chat
            </Link>
          </div>

          <div className="mt-6 flex flex-wrap gap-3">
            {SAFETY_PILLS.map(({ label, icon: Icon, tone }) => (
              <Badge key={label} tone={tone} className="px-3.5 py-1.5 text-xs sm:text-sm">
                <Icon className="h-4 w-4" aria-hidden="true" />
                {label}
              </Badge>
            ))}
          </div>
        </div>

        {/* Visual Editorial Card */}
        <div className="lg:col-span-5">
          <Card elevated className="relative overflow-hidden border-border/80 bg-surface p-6 sm:p-7">
            <div
              aria-hidden="true"
              className="pointer-events-none absolute -right-12 -top-12 h-40 w-40 rounded-full bg-coral-soft"
            />
            <div className="relative space-y-5">
              <div className="flex items-center justify-between">
                <div className="inline-flex items-center gap-2.5">
                  <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-coral text-white">
                    <UtensilsCrossed className="h-5 w-5" aria-hidden="true" />
                  </span>
                  <div>
                    <p className="text-sm font-bold text-charcoal">Genie Order Preview</p>
                    <p className="text-xs text-muted">How Genie protects your order</p>
                  </div>
                </div>
                <Badge tone="herb">Safe</Badge>
              </div>

              <div className="rounded-2xl bg-sand p-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                  Dietary guardrails
                </p>
                <p className="mt-1.5 text-sm font-medium text-charcoal">
                  Checks diet, allergens, restaurant hours, and live prices on
                  every cart and checkout preview.
                </p>
              </div>

              <div className="space-y-2.5 border-t border-border pt-4 text-sm">
                <div className="flex items-center justify-between">
                  <span className="text-muted">Pricing source</span>
                  <span className="font-semibold text-charcoal">Live backend menu</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-muted">Confirmation policy</span>
                  <span className="font-semibold text-charcoal">Explicit separate turn</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-muted">High-value safeguard</span>
                  <span className="font-semibold text-coral">&gt; ₹2,000.00</span>
                </div>
              </div>
            </div>
          </Card>
        </div>
      </section>

      {/* How It Works */}
      <section id="how-it-works" className="mt-20 sm:mt-24">
        <div className="max-w-2xl">
          <p className="text-xs font-semibold uppercase tracking-widest text-coral">
            How it works
          </p>
          <h2 className="mt-2 font-[family-name:var(--font-display)] text-2xl font-bold tracking-tight text-charcoal sm:text-3xl">
            From craving to doorstep, without surprises
          </h2>
        </div>

        <div className="mt-8 grid gap-5 md:grid-cols-3">
          {STEPS.map(({ step, title, description, icon: Icon }) => (
            <Card key={step} interactive className="flex flex-col gap-4">
              <div className="flex items-center justify-between">
                <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-coral-soft text-coral">
                  <Icon className="h-5 w-5" aria-hidden="true" />
                </span>
                <span className="font-[family-name:var(--font-display)] text-2xl font-bold text-sand-deep">
                  {step}
                </span>
              </div>
              <div>
                <h3 className="text-lg font-bold text-charcoal">{title}</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-muted">
                  {description}
                </p>
              </div>
            </Card>
          ))}
        </div>
      </section>

      {/* Feature & Safety Highlights */}
      <section id="features" className="mt-20 grid gap-5 sm:mt-24 lg:grid-cols-2">
        <Card className="bg-sand/70">
          <Badge tone="saffron" className="mb-3">
            Built for real kitchens
          </Badge>
          <h3 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal sm:text-2xl">
            Browse naturally or talk with Genie
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-muted sm:text-base">
            Explore restaurants, menus, cart, checkout, and order tracking
            directly, or ask Genie AI Chat—powered by the same FastAPI backend
            with encrypted server-side sessions and consistent dietary rules.
          </p>
        </Card>

        <Card id="safety" className="bg-charcoal text-cream">
          <Badge tone="herb" className="mb-3">
            Privacy &amp; security first
          </Badge>
          <h3 className="font-[family-name:var(--font-display)] text-xl font-bold text-white sm:text-2xl">
            Zero browser-exposed tokens
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-cream/75 sm:text-base">
            Sessions are sealed inside encrypted HttpOnly cookies using
            AES-256-GCM, CSRF origin checks protect every mutation, and AI chat
            confirmation secrets stay strictly server-side (manual checkout
            tokens stay in memory only).
          </p>
        </Card>
      </section>
    </div>
  );
}
