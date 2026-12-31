import { getSafeRequestId, noStoreJson } from "@/lib/auth/bff";
import { readServerSession } from "@/lib/auth/session";

export async function GET(request: Request) {
  const requestId = getSafeRequestId(request);
  const session = await readServerSession();

  if (!session) {
    return noStoreJson(
      { authenticated: false },
      { status: 200, requestId },
    );
  }

  // Strictly public session metadata — never expose `accessToken`.
  return noStoreJson(
    {
      authenticated: true,
      user_id: session.userId,
      token_scope: session.tokenScope,
      expires_at: session.expiresAt,
    },
    { status: 200, requestId },
  );
}
