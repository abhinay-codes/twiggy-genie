"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { AlertCircle, RefreshCw } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { ProfileForm } from "@/components/profile/profile-form";
import { SecurityPanel } from "@/components/profile/security-panel";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/spinner";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { ProfileResponse } from "@/types/api";

export function ProfileWorkspace() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadProfile = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await apiFetch<ProfileResponse>("/api/profile");
      setProfile(result.data);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401) {
          setSessionInfo(null);
          router.replace("/login?next=/profile");
          return;
        }
        setError(err.message);
      } else {
        setError("Unable to load your profile right now.");
      }
    } finally {
      setLoading(false);
    }
  }, [router, setSessionInfo]);

  useEffect(() => {
    void loadProfile();
  }, [loadProfile]);

  if (loading) {
    return (
      <div className="space-y-6" aria-busy="true" aria-label="Loading profile">
        <Card className="space-y-4 p-7">
          <Skeleton className="h-8 w-56" />
          <Skeleton className="h-4 w-72" />
          <div className="grid gap-4 pt-2 sm:grid-cols-2">
            <Skeleton className="h-11 w-full" />
            <Skeleton className="h-11 w-full" />
          </div>
          <Skeleton className="h-11 w-full" />
          <Skeleton className="h-24 w-full" />
        </Card>
      </div>
    );
  }

  if (error || !profile) {
    return (
      <Card className="p-7 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-berry-soft text-berry">
          <AlertCircle className="h-6 w-6" aria-hidden="true" />
        </div>
        <h2 className="mt-4 font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
          Couldn&apos;t load your profile
        </h2>
        <p className="mt-2 text-sm text-muted">
          {error ?? "Please try again in a moment."}
        </p>
        <div className="mt-6 flex justify-center">
          <Button onClick={() => void loadProfile()}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            Retry
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <ProfileForm profile={profile} onUpdated={setProfile} />
      <SecurityPanel />
    </div>
  );
}
