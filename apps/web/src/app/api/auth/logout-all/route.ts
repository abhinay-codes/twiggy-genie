import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { clearServerSession } from "@/lib/auth/session";
import type { LogoutAllResponse } from "@/types/api";

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  try {
    const result = await backendFetch<LogoutAllResponse>({
      method: "POST",
      path: "/api/auth/logout-all",
      bearerToken: auth.session.accessToken,
      requestId,
    });

    // Backend revokes ALL active `api` tokens including the current one.
    await clearServerSession();
    return noStoreJson(result.data, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}
