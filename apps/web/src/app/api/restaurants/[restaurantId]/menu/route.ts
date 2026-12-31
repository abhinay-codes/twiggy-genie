import { NextResponse } from "next/server";

import { backendFetch } from "@/lib/api/backend-client";
import { getSafeRequestId, handleBackendError, noStoreJson } from "@/lib/auth/bff";
import {
  buildMenuQueryString,
  catalogIdSchema,
  parseMenuQueryParams,
} from "@/lib/schemas/catalog";
import type { MenuListResponse } from "@/types/api";

const PUBLIC_CACHE_HEADER = "public, max-age=30, stale-while-revalidate=60";

export async function GET(
  request: Request,
  context: { params: Promise<{ restaurantId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const { restaurantId } = await context.params;
  const parsedId = catalogIdSchema.safeParse(restaurantId);

  if (!parsedId.success) {
    return noStoreJson(
      { detail: "Invalid restaurant identifier.", code: "INVALID_ID" },
      { status: 400, requestId },
    );
  }

  const url = new URL(request.url);
  const parsedQuery = parseMenuQueryParams(url.searchParams);
  if (!parsedQuery.success) {
    return noStoreJson(
      {
        detail: parsedQuery.error.issues.map((issue) => ({
          loc: ["query", ...issue.path],
          msg: issue.message,
        })),
        code: "VALIDATION_ERROR",
      },
      { status: 422, requestId },
    );
  }

  const qs = buildMenuQueryString(parsedQuery.data);
  const basePath = `/api/restaurants/${encodeURIComponent(parsedId.data)}/menu`;
  const backendPath = qs ? `${basePath}?${qs}` : basePath;

  try {
    const result = await backendFetch<MenuListResponse>({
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
