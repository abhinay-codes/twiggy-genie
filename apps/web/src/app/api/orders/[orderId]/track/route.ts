import { backendFetch } from "@/lib/api/backend-client";
import {
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { uuidParamSchema } from "@/lib/schemas/commerce";
import type { OrderTrackingResponse } from "@/types/api";

export async function GET(
  request: Request,
  context: { params: Promise<{ orderId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const { orderId } = await context.params;
  const parsedId = uuidParamSchema.safeParse(orderId);
  if (!parsedId.success) {
    return noStoreJson(
      { detail: "Invalid order identifier.", code: "INVALID_ID" },
      { status: 400, requestId },
    );
  }

  try {
    const result = await backendFetch<OrderTrackingResponse>({
      method: "GET",
      path: `/api/orders/${encodeURIComponent(parsedId.data)}/track`,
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
