import { ApiError } from "@/lib/api/errors";
import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
  requireApiSession,
} from "@/lib/auth/bff";
import { clearServerSession } from "@/lib/auth/session";
import { changePasswordSchema } from "@/lib/schemas/auth";
import type { ChangePasswordResponse } from "@/types/api";

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const parsed = await parseValidatedJson(request, changePasswordSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<ChangePasswordResponse>({
      method: "POST",
      path: "/api/auth/change-password",
      bearerToken: auth.session.accessToken,
      body: parsed.data,
      requestId,
    });

    // Backend keeps the caller's current `api` token valid and revokes all other `api` tokens.
    return noStoreJson(result.data, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    // Backend returns 401 for BOTH wrong `current_password` and expired bearer token
    // via HTTPException (without `code`). Only clear the cookie on bearer-token failure.
    if (error instanceof ApiError && error.status === 401) {
      const isWrongCurrentPassword = /current password is incorrect/i.test(error.message);
      if (isWrongCurrentPassword) {
        return noStoreJson(
          {
            detail: "Current password is incorrect.",
            code: "INVALID_CURRENT_PASSWORD",
          },
          { status: 401, requestId: error.requestId ?? requestId },
        );
      }
      await clearServerSession();
    }
    return handleBackendError(error, requestId);
  }
}
