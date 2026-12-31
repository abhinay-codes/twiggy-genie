import "server-only";

import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import type { ZodType } from "zod";

import { ApiError } from "@/lib/api/errors";
import {
  clearServerSession,
  readServerSession,
} from "@/lib/auth/session";
import type { SessionPayload } from "@/lib/schemas/session";
import { isValidCsrfOrigin } from "@/lib/security/csrf";

const SAFE_REQUEST_ID_RE = /^[A-Za-z0-9._-]{1,64}$/;

export function getSafeRequestId(request: Request): string {
  const inbound = request.headers.get("x-request-id")?.trim();
  if (inbound && SAFE_REQUEST_ID_RE.test(inbound)) {
    return inbound;
  }
  return randomUUID();
}

export function noStoreJson(
  body: unknown,
  options?: { status?: number; requestId?: string | null; retryAfterSeconds?: number | null },
): NextResponse {
  const headers = new Headers({
    "Cache-Control": "no-store",
    Pragma: "no-cache",
  });
  if (options?.requestId) {
    headers.set("X-Request-ID", options.requestId);
  }
  if (options?.retryAfterSeconds !== null && options?.retryAfterSeconds !== undefined) {
    headers.set("Retry-After", String(options.retryAfterSeconds));
  }
  return NextResponse.json(body, { status: options?.status ?? 200, headers });
}

export function enforceCsrf(request: Request, requestId: string): NextResponse | null {
  if (isValidCsrfOrigin(request)) {
    return null;
  }
  return noStoreJson(
    {
      detail: "Request origin validation failed.",
      code: "CSRF_REJECTED",
    },
    { status: 403, requestId },
  );
}

export async function requireApiSession(
  requestId: string,
): Promise<{ session: SessionPayload } | { response: NextResponse }> {
  const session = await readServerSession();
  if (!session || session.tokenScope !== "api") {
    if (session) {
      await clearServerSession();
    }
    return {
      response: noStoreJson(
        {
          detail: "Authentication required. Please sign in.",
          code: "UNAUTHORIZED",
        },
        { status: 401, requestId },
      ),
    };
  }
  return { session };
}

export async function parseValidatedJson<T>(
  request: Request,
  schema: ZodType<T>,
  requestId: string,
): Promise<{ data: T } | { response: NextResponse }> {
  let raw: unknown;
  try {
    raw = await request.json();
  } catch {
    return {
      response: noStoreJson(
        { detail: "Invalid JSON request body.", code: "INVALID_JSON" },
        { status: 400, requestId },
      ),
    };
  }

  const parsed = schema.safeParse(raw);
  if (!parsed.success) {
    const details = parsed.error.issues.map((issue) => ({
      loc: ["body", ...issue.path],
      msg: issue.message,
    }));
    return {
      response: noStoreJson(
        { detail: details, code: "VALIDATION_ERROR" },
        { status: 422, requestId },
      ),
    };
  }

  return { data: parsed.data };
}

export async function handleBackendError(
  error: unknown,
  requestId: string,
  options?: { clearSessionOn401?: boolean },
): Promise<NextResponse> {
  if (error instanceof ApiError) {
    if (error.status === 401 && options?.clearSessionOn401) {
      await clearServerSession();
    }
    const status = error.status >= 400 && error.status <= 599 ? error.status : 502;
    return noStoreJson(
      {
        detail: error.message,
        code: error.code,
        ...(error.details ? { details: error.details } : {}),
      },
      {
        status,
        requestId: error.requestId ?? requestId,
        retryAfterSeconds: error.retryAfterSeconds,
      },
    );
  }

  // Configuration errors or unexpected exceptions never leak internals to browser clients.
  console.error(
    JSON.stringify({
      event: "bff_unexpected_error",
      request_id: requestId,
      error_type: error instanceof Error ? error.name : typeof error,
    }),
  );
  return noStoreJson(
    {
      detail: "Unable to complete request right now. Please try again shortly.",
      code: "INTERNAL_ERROR",
    },
    { status: 500, requestId },
  );
}
