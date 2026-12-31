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
  CHAT_BFF_TIMEOUT_MS,
  chatRequestSchema,
  sanitizeChatResponse,
} from "@/lib/schemas/chat";
import type { ChatResponse } from "@/types/api";

// Match CHAT_BFF_TIMEOUT_MS (60s) on serverless platforms such as Vercel.
export const maxDuration = 60;

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const auth = await requireApiSession(requestId);
  if ("response" in auth) return auth.response;

  const parsed = await parseValidatedJson(request, chatRequestSchema, requestId);
  if ("response" in parsed) return parsed.response;

  try {
    const result = await backendFetch<ChatResponse>({
      method: "POST",
      path: "/api/chat",
      bearerToken: auth.session.accessToken,
      body: parsed.data,
      requestId,
      timeoutMs: CHAT_BFF_TIMEOUT_MS,
      cache: "no-store",
    });

    const sanitized = sanitizeChatResponse(result.data);
    if (!sanitized) {
      return noStoreJson(
        {
          detail: "Received an unexpected response from the AI assistant.",
          code: "INVALID_CHAT_RESPONSE",
        },
        { status: 502, requestId: result.requestId ?? requestId },
      );
    }

    return noStoreJson(sanitized, {
      status: 200,
      requestId: result.requestId ?? requestId,
    });
  } catch (error) {
    // Preserves structured error codes including CONVERSATION_BUSY (409) and CHAT_TIMEOUT (504),
    // and clears the session cookie if the backend reports 401.
    return handleBackendError(error, requestId, { clearSessionOn401: true });
  }
}
