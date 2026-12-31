import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  handleBackendError,
  noStoreJson,
  parseValidatedJson,
} from "@/lib/auth/bff";
import { writeServerSession } from "@/lib/auth/session";
import { registerSchema } from "@/lib/schemas/auth";
import type { AuthTokenResponse } from "@/types/api";

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const parsed = await parseValidatedJson(request, registerSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<AuthTokenResponse>({
      method: "POST",
      path: "/api/auth/register",
      body: parsed.data,
      requestId,
    });

    if (result.data.token_scope !== "api" || !result.data.access_token) {
      return noStoreJson(
        {
          detail: "Unexpected authentication response from server.",
          code: "INVALID_AUTH_RESPONSE",
        },
        { status: 502, requestId: result.requestId ?? requestId },
      );
    }

    await writeServerSession({
      accessToken: result.data.access_token,
      userId: result.data.user_id,
      tokenScope: result.data.token_scope,
      expiresAt: result.data.expires_at,
    });

    // Return ONLY public session fields — never expose `access_token`.
    return noStoreJson(
      {
        authenticated: true,
        user_id: result.data.user_id,
        token_scope: result.data.token_scope,
        expires_at: result.data.expires_at,
      },
      { status: 201, requestId: result.requestId ?? requestId },
    );
  } catch (error) {
    return handleBackendError(error, requestId);
  }
}
