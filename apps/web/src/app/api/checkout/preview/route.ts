import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { checkoutPreviewSchema } from "@/lib/schemas/commerce";
import type { CheckoutPreviewResponse } from "@/types/api";

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const parsed = await parseValidatedJson(request, checkoutPreviewSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<CheckoutPreviewResponse>({
      method: "POST",
      path: "/api/checkout/preview",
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
