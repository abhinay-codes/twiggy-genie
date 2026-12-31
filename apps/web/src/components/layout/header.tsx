"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { LogOut, Menu, ShoppingBag, User, UtensilsCrossed, X } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { useCart } from "@/components/commerce/cart-provider";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { label: "Restaurants", href: "/restaurants" },
  { label: "Genie Chat", href: "/chat" },
  { label: "How it works", href: "/#how-it-works" },
  { label: "Safety", href: "/#safety" },
] as const;

export function Header() {
  const router = useRouter();
  const { session, loading, logout } = useAuth();
  const { itemCount } = useCart();
  const [menuOpen, setMenuOpen] = useState(false);
  const [signingOut, setSigningOut] = useState(false);

  async function handleLogout() {
    if (signingOut) return;
    setSigningOut(true);
    try {
      await logout();
      setMenuOpen(false);
      router.replace("/");
      router.refresh();
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <header className="sticky top-0 z-40 border-b border-border/80 bg-cream/90 backdrop-blur-md">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
        <Link
          href="/"
          className="inline-flex items-center gap-2.5 rounded-full py-1 pr-2 transition-opacity hover:opacity-85"
        >
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-coral text-white shadow-sm">
            <UtensilsCrossed className="h-5 w-5" aria-hidden="true" />
          </span>
          <span className="font-[family-name:var(--font-display)] text-lg font-bold tracking-tight text-charcoal">
            Twiggy <span className="text-coral">Genie</span>
          </span>
        </Link>

        <nav aria-label="Primary" className="hidden items-center gap-1 md:flex">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              className="rounded-full px-4 py-2 text-sm font-medium text-charcoal-soft transition-colors hover:bg-sand hover:text-charcoal"
            >
              {item.label}
            </Link>
          ))}
        </nav>

        <div className="hidden items-center gap-2 md:flex">
          {loading ? (
            <div className="h-9 w-36 animate-pulse rounded-full bg-sand-deep/60" />
          ) : session ? (
            <>
              <Link
                href="/orders"
                className="rounded-full px-3.5 py-2 text-sm font-medium text-charcoal-soft transition-colors hover:bg-sand hover:text-charcoal"
              >
                Orders
              </Link>
              <Link
                href="/cart"
                className="inline-flex h-9 items-center gap-1.5 rounded-full bg-coral-soft px-3.5 text-sm font-semibold text-coral transition-colors hover:bg-coral hover:text-white"
              >
                <ShoppingBag className="h-4 w-4" aria-hidden="true" />
                Cart{itemCount > 0 ? ` (${itemCount})` : ""}
              </Link>
              <Link
                href="/profile"
                className="inline-flex h-9 items-center gap-1.5 rounded-full border border-border-strong bg-surface px-4 text-sm font-semibold text-charcoal transition-colors hover:bg-sand"
              >
                <User className="h-4 w-4 text-coral" aria-hidden="true" />
                Profile
              </Link>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                loading={signingOut}
                onClick={handleLogout}
              >
                <LogOut className="h-4 w-4" aria-hidden="true" />
                Sign out
              </Button>
            </>
          ) : (
            <>
              <Link
                href="/login"
                className="inline-flex h-9 items-center rounded-full px-4 text-sm font-semibold text-charcoal-soft transition-colors hover:bg-sand hover:text-charcoal"
              >
                Sign in
              </Link>
              <Link
                href="/register"
                className="inline-flex h-9 items-center rounded-full bg-coral px-4 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-coral-hover"
              >
                Create account
              </Link>
            </>
          )}
        </div>

        <button
          type="button"
          onClick={() => setMenuOpen((prev) => !prev)}
          aria-expanded={menuOpen}
          aria-controls="mobile-nav"
          aria-label={menuOpen ? "Close navigation menu" : "Open navigation menu"}
          className="inline-flex h-10 w-10 items-center justify-center rounded-full border border-border bg-surface text-charcoal transition-colors hover:bg-sand md:hidden"
        >
          {menuOpen ? (
            <X className="h-5 w-5" aria-hidden="true" />
          ) : (
            <Menu className="h-5 w-5" aria-hidden="true" />
          )}
        </button>
      </div>

      <div
        id="mobile-nav"
        className={cn(
          "border-t border-border bg-cream px-4 py-3 md:hidden",
          menuOpen ? "block" : "hidden",
        )}
      >
        <nav aria-label="Mobile" className="flex flex-col gap-1">
          {NAV_ITEMS.map((item) => (
            <Link
              key={item.href}
              href={item.href}
              onClick={() => setMenuOpen(false)}
              className="rounded-xl px-3.5 py-2.5 text-sm font-medium text-charcoal hover:bg-sand"
            >
              {item.label}
            </Link>
          ))}
          <div className="mt-2 flex flex-col gap-2 border-t border-border pt-3">
            {session ? (
              <>
                <Link
                  href="/cart"
                  onClick={() => setMenuOpen(false)}
                  className="inline-flex h-10 items-center justify-center gap-2 rounded-full bg-coral px-4 text-sm font-semibold text-white hover:bg-coral-hover"
                >
                  <ShoppingBag className="h-4 w-4" aria-hidden="true" />
                  Cart{itemCount > 0 ? ` (${itemCount})` : ""}
                </Link>
                <Link
                  href="/orders"
                  onClick={() => setMenuOpen(false)}
                  className="inline-flex h-10 items-center justify-center rounded-full border border-border-strong bg-surface px-4 text-sm font-semibold text-charcoal hover:bg-sand"
                >
                  Orders
                </Link>
                <Link
                  href="/profile"
                  onClick={() => setMenuOpen(false)}
                  className="inline-flex h-10 items-center justify-center gap-2 rounded-full border border-border-strong bg-surface px-4 text-sm font-semibold text-charcoal hover:bg-sand"
                >
                  <User className="h-4 w-4 text-coral" aria-hidden="true" />
                  Profile
                </Link>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  loading={signingOut}
                  onClick={handleLogout}
                >
                  <LogOut className="h-4 w-4" aria-hidden="true" />
                  Sign out
                </Button>
              </>
            ) : (
              <>
                <Link
                  href="/login"
                  onClick={() => setMenuOpen(false)}
                  className="inline-flex h-10 items-center justify-center rounded-full border border-border-strong bg-surface px-4 text-sm font-semibold text-charcoal hover:bg-sand"
                >
                  Sign in
                </Link>
                <Link
                  href="/register"
                  onClick={() => setMenuOpen(false)}
                  className="inline-flex h-10 items-center justify-center rounded-full bg-coral px-4 text-sm font-semibold text-white hover:bg-coral-hover"
                >
                  Create account
                </Link>
              </>
            )}
          </div>
        </nav>
      </div>
    </header>
  );
}
