"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertCircle } from "lucide-react";

import { AllergenSelector } from "@/components/auth/allergen-selector";
import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  MIN_PASSWORD_LENGTH,
  parseOptionalNumberInput,
  registerSchema,
} from "@/lib/schemas/auth";
import { DIET_OPTIONS } from "@/lib/schemas/session";
import type { ProfileDiet } from "@/types/api";
import { cn } from "@/lib/utils";

interface AuthSuccessResponse {
  authenticated: true;
  user_id: string;
  token_scope: "api";
  expires_at: string;
}

export function RegisterForm() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("");
  const [diet, setDiet] = useState<ProfileDiet>("nonveg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState("");
  const [deliveryAddress, setDeliveryAddress] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;

    setFormError(null);
    setFieldErrors({});

    const parsed = registerSchema.safeParse({
      email,
      password,
      city,
      diet,
      allergens,
      budget: parseOptionalNumberInput(budget),
      delivery_address: deliveryAddress || null,
    });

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
      const result = await apiFetch<AuthSuccessResponse>("/api/auth/register", {
        method: "POST",
        body: parsed.data,
      });
      setSessionInfo({
        userId: result.data.user_id,
        tokenScope: result.data.token_scope,
        expiresAt: result.data.expires_at,
      });
      router.replace("/profile");
      router.refresh();
    } catch (error) {
      if (error instanceof ApiError) {
        setFormError(error.message);
      } else {
        setFormError("Unable to create your account right now. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card elevated className="mx-auto w-full max-w-xl p-7 sm:p-8">
      <div className="mb-6">
        <h1 className="font-[family-name:var(--font-display)] text-3xl font-bold tracking-tight text-charcoal">
          Create your account
        </h1>
        <p className="mt-1.5 text-sm text-muted">
          Set your dietary preferences once—Twiggy Genie enforces them across
          every cart and checkout preview.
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

      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        <div className="grid gap-4 sm:grid-cols-2">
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
            autoComplete="new-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={fieldErrors.password}
            helperText={`Minimum ${MIN_PASSWORD_LENGTH} characters.`}
            placeholder="Create a strong password"
            disabled={submitting}
          />
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <Input
            label="City"
            type="text"
            name="city"
            autoComplete="address-level2"
            required
            value={city}
            onChange={(e) => setCity(e.target.value)}
            error={fieldErrors.city}
            placeholder="e.g. Bengaluru"
            disabled={submitting}
          />
          <Input
            label="Budget per order (INR, optional)"
            type="number"
            name="budget"
            inputMode="decimal"
            min="0.01"
            step="0.01"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            error={fieldErrors.budget}
            helperText="Leave blank for no budget warning."
            placeholder="e.g. 500"
            disabled={submitting}
          />
        </div>

        <fieldset disabled={submitting} className="space-y-2">
          <legend className="text-sm font-medium text-charcoal">
            Dietary preference
          </legend>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {DIET_OPTIONS.map((option) => {
              const active = diet === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setDiet(option.value)}
                  className={cn(
                    "h-10 rounded-xl border text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                    active
                      ? "border-coral bg-coral text-white shadow-sm"
                      : "border-border bg-surface text-charcoal-soft hover:border-border-strong hover:bg-sand",
                  )}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
          {diet === "jain" && (
            <p className="text-xs font-medium text-herb">
              Jain mode enforces vegetarian AND Jain-friendly dishes (allergens
              are still checked separately).
            </p>
          )}
        </fieldset>

        <AllergenSelector
          value={allergens}
          onChange={setAllergens}
          disabled={submitting}
          error={fieldErrors.allergens}
        />

        <Input
          label="Delivery address (optional)"
          type="text"
          name="delivery_address"
          autoComplete="street-address"
          value={deliveryAddress}
          onChange={(e) => setDeliveryAddress(e.target.value)}
          error={fieldErrors.delivery_address}
          placeholder="Street, area, landmark"
          disabled={submitting}
        />

        <Button type="submit" loading={submitting} className="w-full" size="lg">
          {submitting ? "Creating account..." : "Create account"}
        </Button>
      </form>

      <p className="mt-6 text-center text-sm text-muted">
        Already have an account?{" "}
        <Link href="/login" className="font-semibold text-coral hover:underline">
          Sign in
        </Link>
      </p>
    </Card>
  );
}
