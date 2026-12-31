"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertCircle } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { loginSchema, sanitizeRedirectPath } from "@/lib/schemas/auth";

interface AuthSuccessResponse {
  authenticated: true;
  user_id: string;
  token_scope: "api";
  expires_at: string;
}

export function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { setSessionInfo } = useAuth();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const nextPath = sanitizeRedirectPath(searchParams.get("next"), "/profile");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;

    setFormError(null);
    setFieldErrors({});

    const parsed = loginSchema.safeParse({ email, password });
    if (!parsed.success) {
      const nextErrors: Record<string, string> = {};
      for (const issue of parsed.error.issues) {
        const key = String(issue.path[0] ?? "form");
        if (!nextErrors[key]) nextErrors[key] = issue.message;
      }
      setFieldErrors(nextErrors);
      return;
    }

    setSubmitting(true);
    try {
      const result = await apiFetch<AuthSuccessResponse>("/api/auth/login", {
        method: "POST",
        body: parsed.data,
      });
      setSessionInfo({
        userId: result.data.user_id,
        tokenScope: result.data.token_scope,
        expiresAt: result.data.expires_at,
      });
      router.replace(nextPath);
      router.refresh();
    } catch (error) {
      if (error instanceof ApiError) {
        setFormError(error.message);
      } else {
        setFormError("Unable to sign in right now. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card elevated className="mx-auto w-full max-w-md p-7 sm:p-8">
      <div className="mb-6">
        <h1 className="font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal">
          Welcome back
        </h1>
        <p className="mt-1.5 text-sm text-muted">
          Sign in to manage your dietary profile and orders.
        </p>
      </div>

      {formError && (
        <div
          role="alert"
          className="mb-5 flex items-start gap-2.5 rounded-xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{formError}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Input
          label="Email"
          type="email"
          name="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={fieldErrors.email}
          placeholder="you@example.com"
          disabled={submitting}
        />

        <Input
          label="Password"
          type="password"
          name="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          error={fieldErrors.password}
          placeholder="Enter your password"
          disabled={submitting}
        />

        <Button type="submit" loading={submitting} className="mt-2 w-full" size="lg">
          {submitting ? "Signing in..." : "Sign in"}
        </Button>
      </form>

      <p className="mt-6 text-center text-sm text-muted">
        New to Twiggy Genie?{" "}
        <Link
          href="/register"
          className="font-semibold text-coral hover:underline"
        >
          Create an account
        </Link>
      </p>
    </Card>
  );
}
