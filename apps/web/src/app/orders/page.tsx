import { redirect } from "next/navigation";

import { OrdersList } from "@/components/commerce/orders-list";
import { readServerSession } from "@/lib/auth/session";

export const dynamic = "force-dynamic";

export default async function OrdersPage() {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    redirect("/login?next=/orders");
  }

  return (
    <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <div className="mb-8">
        <p className="text-xs font-semibold uppercase tracking-widest text-coral">
          History
        </p>
        <h1 className="mt-1 font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal sm:text-4xl">
          Your orders
        </h1>
      </div>
      <OrdersList />
    </div>
  );
}
