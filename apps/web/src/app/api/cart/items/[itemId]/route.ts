import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import {
  cartItemUpdateSchema,
  expectedVersionParamSchema,
  uuidParamSchema,
} from "@/lib/schemas/commerce";
import type { CartResponse } from "@/types/api";

export async function PUT(
  request: Request,
  context: { params: Promise<{ itemId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const { itemId } = await context.params;
  const parsedId = uuidParamSchema.safeParse(itemId);
  if (!parsedId.success) {
    return noStoreJson(
      { detail: "Invalid cart item identifier.", code: "INVALID_ID" },
      { status: 400, requestId },
    );
  }

  const parsed = await parseValidatedJson(request, cartItemUpdateSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<CartResponse>({
      method: "PUT",
      path: `/api/cart/items/${encodeURIComponent(parsedId.data)}`,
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

export async function DELETE(
  request: Request,
  context: { params: Promise<{ itemId: string }> },
) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const { itemId } = await context.params;
  const parsedId = uuidParamSchema.safeParse(itemId);
  if (!parsedId.success) {
    return noStoreJson(
      { detail: "Invalid cart item identifier.", code: "INVALID_ID" },
      { status: 400, requestId },
    );
  }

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

  const basePath = `/api/cart/items/${encodeURIComponent(parsedId.data)}`;
  const backendPath =
    parsedVersion.data !== undefined
      ? `${basePath}?expected_version=${parsedVersion.data}`
      : basePath;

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
