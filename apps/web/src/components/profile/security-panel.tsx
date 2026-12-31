"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  CheckCircle2,
  KeyRound,
  LogOut,
  ShieldAlert,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import { clearChatTabSession } from "@/lib/chat/presentation";
import {
  changePasswordSchema,
  MIN_PASSWORD_LENGTH,
} from "@/lib/schemas/auth";
import type { ChangePasswordResponse, LogoutAllResponse } from "@/types/api";

export function SecurityPanel() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [pwErrors, setPwErrors] = useState<Record<string, string>>({});
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSuccess, setPwSuccess] = useState<string | null>(null);
  const [changingPw, setChangingPw] = useState(false);

  const [confirmLogoutAll, setConfirmLogoutAll] = useState(false);
  const [loggingOutAll, setLoggingOutAll] = useState(false);
  const [logoutAllError, setLogoutAllError] = useState<string | null>(null);

  async function handlePasswordSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (changingPw) return;

    setPwError(null);
    setPwSuccess(null);
    setPwErrors({});

    const parsed = changePasswordSchema.safeParse({
      current_password: currentPassword,
      new_password: newPassword,
    });
    if (!parsed.success) {
      const nextErrors: Record<string, string> = {};
      for (const issue of parsed.error.issues) {
        const key = String(issue.path[0] ?? "form");
        if (!nextErrors[key]) nextErrors[key] = issue.message;
      }
      setPwErrors(nextErrors);
      return;
    }

    setChangingPw(true);
    try {
      const result = await apiFetch<ChangePasswordResponse>(
        "/api/auth/change-password",
        { method: "POST", body: parsed.data },
      );
      setCurrentPassword("");
      setNewPassword("");
      const revoked = result.data.revoked_other_tokens;
      setPwSuccess(
        revoked > 0
          ? `Password updated. ${revoked} other active session${revoked === 1 ? " was" : "s were"} signed out; this session remains active.`
          : "Password updated. No other active sessions were signed out; this session remains active.",
      );
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.status === 401 && error.code !== "INVALID_CURRENT_PASSWORD") {
          setSessionInfo(null);
          router.replace("/login?next=/profile");
          return;
        }
        setPwError(error.message);
      } else {
        setPwError("Unable to change password right now.");
      }
    } finally {
      setChangingPw(false);
    }
  }

  async function handleLogoutAll() {
    if (loggingOutAll) return;
    setLogoutAllError(null);
    setLoggingOutAll(true);
    try {
      await apiFetch<LogoutAllResponse>("/api/auth/logout-all", {
        method: "POST",
      });
      clearChatTabSession();
      setSessionInfo(null);
      router.replace("/login");
      router.refresh();
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.status === 401) {
          clearChatTabSession();
          setSessionInfo(null);
          router.replace("/login");
          return;
        }
        setLogoutAllError(error.message);
      } else {
        setLogoutAllError("Unable to sign out all sessions right now.");
      }
    } finally {
      setLoggingOutAll(false);
    }
  }

  return (
    <div className="space-y-6">
      <Card className="p-6 sm:p-7">
        <div className="mb-5 flex items-start gap-3">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-coral-soft text-coral">
            <KeyRound className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <h2 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
              Change password
            </h2>
            <p className="mt-0.5 text-sm text-muted">
              Changing your password revokes all other active API sessions while
              keeping your current session signed in.
            </p>
          </div>
        </div>

        {pwError && (
          <div
            role="alert"
            className="mb-4 flex items-start gap-2.5 rounded-xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{pwError}</span>
          </div>
        )}

        {pwSuccess && (
          <div
            role="status"
            className="mb-4 flex items-start gap-2.5 rounded-xl border border-herb/25 bg-herb-soft px-4 py-3 text-sm text-herb"
          >
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{pwSuccess}</span>
          </div>
        )}

        <form onSubmit={handlePasswordSubmit} noValidate className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Input
              label="Current password"
              type="password"
              autoComplete="current-password"
              required
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              error={pwErrors.current_password}
              disabled={changingPw}
            />
            <Input
              label="New password"
              type="password"
              autoComplete="new-password"
              required
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              error={pwErrors.new_password}
              helperText={`Minimum ${MIN_PASSWORD_LENGTH} characters.`}
              disabled={changingPw}
            />
          </div>
          <Button type="submit" loading={changingPw}>
            {changingPw ? "Updating..." : "Update password"}
          </Button>
        </form>
      </Card>

      <Card className="border-berry/20 bg-surface p-6 sm:p-7">
        <div className="mb-4 flex items-start gap-3">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-berry-soft text-berry">
            <ShieldAlert className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <h2 className="font-[family-name:var(--font-display)] text-xl font-bold text-charcoal">
              Sign out everywhere
            </h2>
            <p className="mt-0.5 text-sm text-muted">
              Revoke all active API sessions for your account, including this
              device. You will need to sign in again.
            </p>
          </div>
        </div>

        {logoutAllError && (
          <div
            role="alert"
            className="mb-4 flex items-start gap-2.5 rounded-xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{logoutAllError}</span>
          </div>
        )}

        {confirmLogoutAll ? (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="button"
              variant="danger"
              loading={loggingOutAll}
              onClick={handleLogoutAll}
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              {loggingOutAll ? "Signing out..." : "Confirm sign out everywhere"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              disabled={loggingOutAll}
              onClick={() => setConfirmLogoutAll(false)}
            >
              Cancel
            </Button>
          </div>
        ) : (
          <Button
            type="button"
            variant="secondary"
            onClick={() => setConfirmLogoutAll(true)}
          >
            <LogOut className="h-4 w-4" aria-hidden="true" />
            Sign out of all sessions
          </Button>
        )}
      </Card>
    </div>
  );
}
