import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { orderCancelSchema, uuidParamSchema } from "@/lib/schemas/commerce";
import type { OrderResponse } from "@/types/api";

export async function POST(
  request: Request,
  context: { params: Promise<{ orderId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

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

  const parsed = await parseValidatedJson(request, orderCancelSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<OrderResponse>({
      method: "POST",
      path: `/api/orders/${encodeURIComponent(parsedId.data)}/cancel`,
      bearerToken: auth.session.accessToken,
      body: parsed.data,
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
