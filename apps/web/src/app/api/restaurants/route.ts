import { NextResponse } from "next/server";

import { backendFetch } from "@/lib/api/backend-client";
import { getSafeRequestId, handleBackendError, noStoreJson } from "@/lib/auth/bff";
import {
  buildRestaurantQueryString,
  parseRestaurantQueryParams,
} from "@/lib/schemas/catalog";
import type { RestaurantListResponse } from "@/types/api";

const PUBLIC_CACHE_HEADER = "public, max-age=30, stale-while-revalidate=60";

export async function GET(request: Request) {
  const requestId = getSafeRequestId(request);
  const url = new URL(request.url);
  const parsed = parseRestaurantQueryParams(url.searchParams);

  if (!parsed.success) {
    return noStoreJson(
      {
        detail: parsed.error.issues.map((issue) => ({
          loc: ["query", ...issue.path],
          msg: issue.message,
        })),
        code: "VALIDATION_ERROR",
      },
      { status: 422, requestId },
    );
  }

  const qs = buildRestaurantQueryString(parsed.data);
  const backendPath = qs ? `/api/restaurants?${qs}` : "/api/restaurants";

  try {
    const result = await backendFetch<RestaurantListResponse>({
      method: "GET",
      path: backendPath,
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
