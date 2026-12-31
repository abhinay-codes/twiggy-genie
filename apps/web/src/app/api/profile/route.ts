import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { profileUpdateSchema } from "@/lib/schemas/auth";
import type { ProfileResponse } from "@/types/api";

export async function GET(request: Request) {
  const requestId = getSafeRequestId(request);
  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  try {
    // Always derive `user_id` strictly from the verified server-side session (no client ID input).
    const result = await backendFetch<ProfileResponse>({
      method: "GET",
      path: `/api/profiles/${encodeURIComponent(auth.session.userId)}`,
      bearerToken: auth.session.accessToken,
      requestId,
    });
    return noStoreJson(result.data, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}

export async function PUT(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const parsed = await parseValidatedJson(request, profileUpdateSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<ProfileResponse>({
      method: "PUT",
      path: `/api/profiles/${encodeURIComponent(auth.session.userId)}`,
      bearerToken: auth.session.accessToken,
      body: parsed.data,
      requestId,
    });
    return noStoreJson(result.data, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}
