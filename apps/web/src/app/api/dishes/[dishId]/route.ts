import { NextResponse } from "next/server";

import { backendFetch } from "@/lib/api/backend-client";
import { getSafeRequestId, handleBackendError, noStoreJson } from "@/lib/auth/bff";
import { catalogIdSchema } from "@/lib/schemas/catalog";
import type { DishDetail } from "@/types/api";

const PUBLIC_CACHE_HEADER = "public, max-age=30, stale-while-revalidate=60";

export async function GET(
  request: Request,
  context: { params: Promise<{ dishId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const { dishId } = await context.params;
  const parsedId = catalogIdSchema.safeParse(dishId);

  if (!parsedId.success) {
    return noStoreJson(
      { detail: "Invalid dish identifier.", code: "INVALID_ID" },
      { status: 400, requestId },
    );
  }

  try {
    const result = await backendFetch<DishDetail>({
      method: "GET",
      path: `/api/dishes/${encodeURIComponent(parsedId.data)}`,
      requestId,
      cache: "no-store",
    });

    return NextResponse.json(result.data, {
      status: 200,
      headers: {
        "Cache-Control": PUBLIC_CACHE_HEADER,
        "X-Request-ID": result.requestId ?? requestId,
      },
    });
  } catch (error) {
    return handleBackendError(error, requestId);
  }
}
