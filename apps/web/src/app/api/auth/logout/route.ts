import { backendFetch } from "@/lib/api/backend-client";
import {
  enforceCsrf,
  getSafeRequestId,
  noStoreJson,
} from "@/lib/auth/bff";
import {
  clearServerSession,
  readServerSession,
} from "@/lib/auth/session";

export async function POST(request: Request) {
  const requestId = getSafeRequestId(request);
  const csrfError = enforceCsrf(request, requestId);
  if (csrfError) return csrfError;

  const session = await readServerSession();
  try {
    if (session) {
      await backendFetch({
        method: "POST",
        path: "/api/auth/revoke",
        bearerToken: session.accessToken,
        requestId,
      });
    }
  } catch {
    // Always clear the local cookie even if backend revocation fails or token already expired.
  } finally {
    await clearServerSession();
  }

  return noStoreJson({ status: "logged_out" }, { status: 200, requestId });
}
