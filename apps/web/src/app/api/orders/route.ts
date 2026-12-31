import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { orderListQuerySchema, orderPlaceSchema } from "@/lib/schemas/commerce";
import type { OrderListResponse, OrderResponse } from "@/types/api";

export async function GET(request: Request) {
  const requestId = getSafeRequestId(request);
  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const url = new URL(request.url);
  const parsedQuery = orderListQuerySchema.safeParse({
    limit: url.searchParams.get("limit"),
    offset: url.searchParams.get("offset"),
  });
  if (!parsedQuery.success) {
    return noStoreJson(
      { detail: "Invalid pagination parameters.", code: "VALIDATION_ERROR" },
      { status: 422, requestId },
    );
  }

  try {
    const result = await backendFetch<OrderListResponse>({
      method: "GET",
      path: `/api/orders?limit=${parsedQuery.data.limit}&offset=${parsedQuery.data.offset}`,
      bearerToken: auth.session.accessToken,
      requestId,
      cache: "no-store",
    });
    return noStoreJson(result.data, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const parsed = await parseValidatedJson(request, orderPlaceSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<OrderResponse>({
      method: "POST",
      path: "/api/orders",
      bearerToken: auth.session.accessToken,
      body: parsed.data,
      requestId,
      cache: "no-store",
    });
    return noStoreJson(result.data, {
      status: 201,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}
