import { notFound, redirect } from "next/navigation";

import { OrderDetailWorkspace } from "@/components/commerce/order-detail-workspace";
import { readServerSession } from "@/lib/auth/session";
import { uuidParamSchema } from "@/lib/schemas/commerce";

export const dynamic = "force-dynamic";

export default async function OrderDetailPage({
  params,
}: {
  params: Promise<{ orderId: string }>;
}) {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    const { orderId } = await params;
    redirect(`/login?next=${encodeURIComponent(`/orders/${orderId}`)}`);
  }

  const { orderId } = await params;
  const parsedId = uuidParamSchema.safeParse(orderId);
  if (!parsedId.success) {
    notFound();
  }

  return (
    <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6 sm:py-12 lg:px-8">
      <OrderDetailWorkspace orderId={parsedId.data} />
    </div>
  );
}
