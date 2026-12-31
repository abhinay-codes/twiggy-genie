import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { expectedVersionParamSchema } from "@/lib/schemas/commerce";
import type { CartResponse } from "@/types/api";

export async function GET(request: Request) {
  const requestId = getSafeRequestId(request);
  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  try {
    const result = await backendFetch<CartResponse>({
      method: "GET",
      path: "/api/cart",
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

export async function DELETE(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const url = new URL(request.url);
  const parsedVersion = expectedVersionParamSchema.safeParse(
    url.searchParams.get("expected_version"),
  );
  if (!parsedVersion.success) {
    return noStoreJson(
      { detail: "Invalid expected_version query parameter.", code: "VALIDATION_ERROR" },
      { status: 422, requestId },
    );
  }

  const backendPath =
    parsedVersion.data !== undefined
      ? `/api/cart?expected_version=${parsedVersion.data}`
      : "/api/cart";

  try {
    const result = await backendFetch<CartResponse>({
      method: "DELETE",
      path: backendPath,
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
