"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  CheckCircle2,
  LocateFixed,
  Save,
  Undo2,
} from "lucide-react";

import { AllergenSelector } from "@/components/auth/allergen-selector";
import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  parseOptionalNumberInput,
  profileUpdateSchema,
} from "@/lib/schemas/auth";
import { DIET_OPTIONS } from "@/lib/schemas/session";
import type { ProfileDiet, ProfileResponse } from "@/types/api";
import { cn } from "@/lib/utils";

export interface ProfileFormProps {
  profile: ProfileResponse;
  onUpdated: (next: ProfileResponse) => void;
}

function sortedKey(items: string[]): string {
  return [...items].sort().join(",");
}

export function ProfileForm({ profile, onUpdated }: ProfileFormProps) {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [diet, setDiet] = useState<ProfileDiet>(profile.diet);
  const [allergens, setAllergens] = useState<string[]>([...profile.allergens].sort());
  const [city, setCity] = useState(profile.city);
  const [budget, setBudget] = useState(
    profile.budget !== null ? String(profile.budget) : "",
  );
  const [deliveryAddress, setDeliveryAddress] = useState(
    profile.delivery_address ?? "",
  );
  const [deliveryLat, setDeliveryLat] = useState(
    profile.delivery_lat !== null ? String(profile.delivery_lat) : "",
  );
  const [deliveryLng, setDeliveryLng] = useState(
    profile.delivery_lng !== null ? String(profile.delivery_lng) : "",
  );

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [geoMsg, setGeoMsg] = useState<string | null>(null);
  const [locating, setLocating] = useState(false);
  const [saving, setSaving] = useState(false);

  const isDirty = useMemo(() => {
    const baseBudget = profile.budget !== null ? String(profile.budget) : "";
    const baseLat = profile.delivery_lat !== null ? String(profile.delivery_lat) : "";
    const baseLng = profile.delivery_lng !== null ? String(profile.delivery_lng) : "";
    return (
      diet !== profile.diet ||
      sortedKey(allergens) !== sortedKey(profile.allergens) ||
      city.trim() !== profile.city ||
      budget.trim() !== baseBudget ||
      deliveryAddress.trim() !== (profile.delivery_address ?? "") ||
      deliveryLat.trim() !== baseLat ||
      deliveryLng.trim() !== baseLng
    );
  }, [profile, diet, allergens, city, budget, deliveryAddress, deliveryLat, deliveryLng]);

  useEffect(() => {
    if (!isDirty) return;
    function handleBeforeUnload(event: BeforeUnloadEvent) {
      event.preventDefault();
    }
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  function resetToSaved() {
    setDiet(profile.diet);
    setAllergens([...profile.allergens].sort());
    setCity(profile.city);
    setBudget(profile.budget !== null ? String(profile.budget) : "");
    setDeliveryAddress(profile.delivery_address ?? "");
    setDeliveryLat(profile.delivery_lat !== null ? String(profile.delivery_lat) : "");
    setDeliveryLng(profile.delivery_lng !== null ? String(profile.delivery_lng) : "");
    setFieldErrors({});
    setFormError(null);
    setSuccessMsg(null);
    setGeoMsg(null);
  }

  function handleUseCurrentLocation() {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setGeoMsg("Geolocation is not supported in this browser.");
      return;
    }
    setLocating(true);
    setGeoMsg(null);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setDeliveryLat(pos.coords.latitude.toFixed(6));
        setDeliveryLng(pos.coords.longitude.toFixed(6));
        setGeoMsg("Coordinates filled from your browser. Remember to save changes.");
        setLocating(false);
      },
      () => {
        setGeoMsg("Location permission was denied or unavailable. Enter coordinates manually if needed.");
        setLocating(false);
      },
      { timeout: 10_000 },
    );
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;

    setFormError(null);
    setSuccessMsg(null);
    setFieldErrors({});

    const parsed = profileUpdateSchema.safeParse({
      diet,
      allergens,
      city,
      budget: parseOptionalNumberInput(budget),
      delivery_address: deliveryAddress || null,
      delivery_lat: parseOptionalNumberInput(deliveryLat),
      delivery_lng: parseOptionalNumberInput(deliveryLng),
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

    setSaving(true);
    try {
      const result = await apiFetch<ProfileResponse>("/api/profile", {
        method: "PUT",
        body: parsed.data,
      });
      onUpdated(result.data);
      setAllergens([...result.data.allergens].sort());
      setBudget(result.data.budget !== null ? String(result.data.budget) : "");
      setDeliveryLat(
        result.data.delivery_lat !== null ? String(result.data.delivery_lat) : "",
      );
      setDeliveryLng(
        result.data.delivery_lng !== null ? String(result.data.delivery_lng) : "",
      );
      setDeliveryAddress(result.data.delivery_address ?? "");
      setSuccessMsg("Your dietary profile has been saved.");
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.status === 401) {
          setSessionInfo(null);
          router.replace("/login?next=/profile");
          return;
        }
        setFormError(error.message);
      } else {
        setFormError("Unable to save profile changes right now.");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="p-6 sm:p-7">
      <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
            Dietary &amp; delivery profile
          </h2>
          <p className="mt-1 text-sm text-muted">
            {profile.email ?? "Signed-in account"} · Updated{" "}
            {new Date(profile.updated_at).toLocaleString()}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {profile.jain_required && <Badge tone="herb">Jain required</Badge>}
          {isDirty && <Badge tone="saffron">Unsaved changes</Badge>}
        </div>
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

      {successMsg && (
        <div
          role="status"
          className="mb-5 flex items-start gap-2.5 rounded-xl border border-herb/25 bg-herb-soft px-4 py-3 text-sm text-herb"
        >
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{successMsg}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} noValidate className="space-y-5">
        <fieldset disabled={saving} className="space-y-2">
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
              Jain sets <code>jain_required = true</code> on the backend (veg and
              Jain-friendly dishes only). Allergens are enforced separately.
            </p>
          )}
        </fieldset>

        <AllergenSelector
          value={allergens}
          onChange={setAllergens}
          disabled={saving}
          error={fieldErrors.allergens}
        />

        <div className="grid gap-4 sm:grid-cols-2">
          <Input
            label="City"
            type="text"
            required
            value={city}
            onChange={(e) => setCity(e.target.value)}
            error={fieldErrors.city}
            disabled={saving}
          />
          <Input
            label="Advisory budget per order (INR)"
            type="number"
            inputMode="decimal"
            min="0.01"
            step="0.01"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            error={fieldErrors.budget}
            helperText="Shows warnings when exceeded; never blocks ordering."
            placeholder="No limit"
            disabled={saving}
          />
        </div>

        <Input
          label="Default delivery address"
          type="text"
          value={deliveryAddress}
          onChange={(e) => setDeliveryAddress(e.target.value)}
          error={fieldErrors.delivery_address}
          placeholder="Street, area, landmark"
          disabled={saving}
        />

        <div className="rounded-2xl border border-border bg-sand/50 p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-sm font-medium text-charcoal">
                Delivery coordinates <span className="font-normal text-muted">(optional)</span>
              </p>
              <p className="text-xs text-muted">
                Provide both latitude and longitude together for distance-based
                ETA estimates, or leave both empty.
              </p>
            </div>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              loading={locating}
              disabled={saving}
              onClick={handleUseCurrentLocation}
            >
              <LocateFixed className="h-4 w-4" aria-hidden="true" />
              Use current location
            </Button>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label="Latitude"
              type="number"
              inputMode="decimal"
              step="any"
              value={deliveryLat}
              onChange={(e) => setDeliveryLat(e.target.value)}
              error={fieldErrors.delivery_lat}
              placeholder="e.g. 12.9716"
              disabled={saving}
            />
            <Input
              label="Longitude"
              type="number"
              inputMode="decimal"
              step="any"
              value={deliveryLng}
              onChange={(e) => setDeliveryLng(e.target.value)}
              error={fieldErrors.delivery_lng}
              placeholder="e.g. 77.5946"
              disabled={saving}
            />
          </div>
          {geoMsg && <p className="mt-2 text-xs text-muted">{geoMsg}</p>}
        </div>

        <div className="flex flex-wrap items-center gap-3 pt-1">
          <Button type="submit" loading={saving} disabled={!isDirty && !saving}>
            <Save className="h-4 w-4" aria-hidden="true" />
            {saving ? "Saving..." : "Save changes"}
          </Button>
          <Button
            type="button"
            variant="ghost"
            disabled={!isDirty || saving}
            onClick={resetToSaved}
          >
            <Undo2 className="h-4 w-4" aria-hidden="true" />
            Reset
          </Button>
        </div>
      </form>
    </Card>
  );
}
