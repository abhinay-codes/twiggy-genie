import "server-only";

import { createCipheriv, createDecipheriv, hkdfSync, randomBytes } from "node:crypto";
import { cookies } from "next/headers";

import {
  sessionPayloadSchema,
  type SessionPayload,
} from "@/lib/schemas/session";
import { getServerEnv } from "@/lib/security/env";
import type { PublicSessionInfo } from "@/types/api";

export const SESSION_COOKIE_NAME = "tg_session";
const IV_BYTES = 12;
const AUTH_TAG_BYTES = 16;
const MAX_COOKIE_AGE_SECONDS = 60 * 60 * 24; // Matches backend 24h API token TTL cap.
const KEY_INFO = Buffer.from("twiggy-genie-web-session-aes-256-gcm-v1", "utf8");

function deriveKey(secret: string): Buffer {
  // HKDF-SHA256 produces a dedicated 32-byte AES-256-GCM key from the configured secret.
  const derived = hkdfSync(
    "sha256",
    Buffer.from(secret, "utf8"),
    Buffer.alloc(0),
    KEY_INFO,
    32,
  );
  return Buffer.from(derived);
}

/**
 * Encrypt and authenticate a session payload using AES-256-GCM.
 * Format: base64url(iv[12] || authTag[16] || ciphertext).
 */
export function sealSession(payload: SessionPayload, secret?: string): string {
  const validated = sessionPayloadSchema.parse(payload);
  const key = deriveKey(secret ?? getServerEnv().SESSION_COOKIE_SECRET);
  const iv = randomBytes(IV_BYTES);
  const cipher = createCipheriv("aes-256-gcm", key, iv);
  const plaintext = Buffer.from(JSON.stringify(validated), "utf8");
  const ciphertext = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  const authTag = cipher.getAuthTag();
  return Buffer.concat([iv, authTag, ciphertext]).toString("base64url");
}

/**
 * Verify, decrypt, validate, and expiry-check a sealed session cookie.
 * Returns `null` silently on any tampering, malformed data, or expiration.
 * Never logs cookies, secrets, or tokens.
 */
export function unsealSession(
  sealed: string | undefined,
  secret?: string,
): SessionPayload | null {
  if (!sealed || sealed.length > 8192) {
    return null;
  }

  try {
    const raw = Buffer.from(sealed, "base64url");
    if (raw.length <= IV_BYTES + AUTH_TAG_BYTES) {
      return null;
    }
    const iv = raw.subarray(0, IV_BYTES);
    const authTag = raw.subarray(IV_BYTES, IV_BYTES + AUTH_TAG_BYTES);
    const ciphertext = raw.subarray(IV_BYTES + AUTH_TAG_BYTES);

    const key = deriveKey(secret ?? getServerEnv().SESSION_COOKIE_SECRET);
    const decipher = createDecipheriv("aes-256-gcm", key, iv);
    decipher.setAuthTag(authTag);

    const plaintext = Buffer.concat([
      decipher.update(ciphertext),
      decipher.final(),
    ]).toString("utf8");

    const parsed = sessionPayloadSchema.safeParse(JSON.parse(plaintext));
    if (!parsed.success) {
      return null;
    }

    const expiresMs = Date.parse(parsed.data.expiresAt);
    if (!Number.isFinite(expiresMs) || expiresMs <= Date.now()) {
      return null;
    }
    return parsed.data;
  } catch {
    return null;
  }
}

/** Compute cookie Max-Age capped strictly so the cookie never outlives the backend token. */
export function computeSessionMaxAgeSeconds(expiresAtIso: string): number {
  const remainingSeconds = Math.floor((Date.parse(expiresAtIso) - Date.now()) / 1000);
  if (!Number.isFinite(remainingSeconds) || remainingSeconds <= 0) {
    return 0;
  }
  return Math.min(remainingSeconds, MAX_COOKIE_AGE_SECONDS);
}

export async function readServerSession(): Promise<SessionPayload | null> {
  const jar = await cookies();
  return unsealSession(jar.get(SESSION_COOKIE_NAME)?.value);
}

export async function writeServerSession(payload: SessionPayload): Promise<void> {
  const maxAge = computeSessionMaxAgeSeconds(payload.expiresAt);
  if (maxAge <= 0) {
    await clearServerSession();
    return;
  }
  const sealed = sealSession(payload);
  const jar = await cookies();
  jar.set(SESSION_COOKIE_NAME, sealed, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge,
    expires: new Date(Date.now() + maxAge * 1000),
  });
}

export async function clearServerSession(): Promise<void> {
  const jar = await cookies();
  jar.set(SESSION_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 0,
    expires: new Date(0),
  });
}

/** Project a server session into non-sensitive metadata safe for Client Components. */
export function toPublicSessionInfo(
  session: SessionPayload | null,
): PublicSessionInfo | null {
  if (!session) return null;
  return {
    userId: session.userId,
    tokenScope: session.tokenScope,
    expiresAt: session.expiresAt,
  };
}
