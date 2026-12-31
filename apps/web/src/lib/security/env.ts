import "server-only";

import { z } from "zod";

const PLACEHOLDER_SECRET_MARKERS = [
  "replace_with",
  "replace-with",
  "placeholder",
  "changeme",
  "change-me",
  "change_me",
  "your-secret",
  "your_secret",
  "example-secret",
  "example_secret",
] as const;

function isPlaceholderSecret(raw: string): boolean {
  const lowered = raw.trim().toLowerCase();
  return PLACEHOLDER_SECRET_MARKERS.some((marker) => lowered.includes(marker));
}

const serverEnvSchema = z
  .object({
    BACKEND_API_URL: z
      .string()
      .url("BACKEND_API_URL must be a valid URL (e.g. http://127.0.0.1:8000).")
      .refine(
        (val) => val.startsWith("http://") || val.startsWith("https://"),
        "BACKEND_API_URL must use http:// or https://.",
      ),
    SESSION_COOKIE_SECRET: z
      .string()
      .min(32, "SESSION_COOKIE_SECRET must be at least 32 characters long."),
    APP_ORIGIN: z.string().url().optional(),
  })
  .superRefine((data, ctx) => {
    if (process.env.NODE_ENV !== "production") {
      return;
    }
    if (isPlaceholderSecret(data.SESSION_COOKIE_SECRET)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["SESSION_COOKIE_SECRET"],
        message: "SESSION_COOKIE_SECRET must not use a placeholder value in production.",
      });
    }
    if (!data.APP_ORIGIN || !data.APP_ORIGIN.startsWith("https://")) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ["APP_ORIGIN"],
        message: "APP_ORIGIN must be configured with https:// in production.",
      });
    }
  });

export type ServerEnv = z.infer<typeof serverEnvSchema>;

let cachedEnv: ServerEnv | null = null;

/**
 * Lazily validate server-only environment configuration so static builds never crash
 * when runtime secrets are absent at build time.
 * Never reads `backend/.env` and never exposes values in error messages.
 */
export function getServerEnv(): ServerEnv {
  if (cachedEnv) {
    return cachedEnv;
  }

  const parsed = serverEnvSchema.safeParse({
    BACKEND_API_URL: process.env.BACKEND_API_URL,
    SESSION_COOKIE_SECRET: process.env.SESSION_COOKIE_SECRET,
    APP_ORIGIN: process.env.APP_ORIGIN || undefined,
  });

  if (!parsed.success) {
    const fields = parsed.error.issues
      .map((issue) => issue.path.join("."))
      .filter(Boolean);
    throw new Error(
      `Invalid or missing server environment configuration (${[...new Set(fields)].join(", ")}).`,
    );
  }

  cachedEnv = {
    ...parsed.data,
    BACKEND_API_URL: parsed.data.BACKEND_API_URL.replace(/\/+$/, ""),
    APP_ORIGIN: parsed.data.APP_ORIGIN?.replace(/\/+$/, ""),
  };
  return cachedEnv;
}
