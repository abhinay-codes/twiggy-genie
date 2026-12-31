import { redirect } from "next/navigation";

import { CheckoutWorkspace } from "@/components/commerce/checkout-workspace";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function CheckoutPage() {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    redirect("/login?next=/checkout");
  }

  return (
    <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div className="mb-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-coral">
          Checkout
        </p>
        <h1 className="mt-1 font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
          Review &amp; confirm order
        </h1>
      </div>
      <CheckoutWorkspace />
    </div>
  );
}
