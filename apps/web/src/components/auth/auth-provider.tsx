"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import { apiFetch } from "@/lib/api/client";
import { clearChatTabSession } from "@/lib/chat/presentation";
import type { PublicSessionInfo } from "@/types/api";

interface SessionApiResponse {
  authenticated: boolean;
  user_id?: string;
  token_scope?: "api" | "eval" | "mcp";
  expires_at?: string;
}

interface AuthContextValue {
  session: PublicSessionInfo | null;
  loading: boolean;
  refreshSession: () => Promise<void>;
  setSessionInfo: (info: PublicSessionInfo | null) => void;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<PublicSessionInfo | null>(null);
  const [loading, setLoading] = useState(true);

  const refreshSession = useCallback(async () => {
    try {
      const result = await apiFetch<SessionApiResponse>("/api/auth/session");
      if (
        result.data.authenticated &&
        result.data.user_id &&
        result.data.token_scope &&
        result.data.expires_at
      ) {
        setSession({
          userId: result.data.user_id,
          tokenScope: result.data.token_scope,
          expiresAt: result.data.expires_at,
        });
      } else {
        setSession(null);
      }
    } catch {
      setSession(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  const logout = useCallback(async () => {
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
    } catch {
      // Cookie is always cleared server-side; reset local UI state regardless.
    } finally {
      clearChatTabSession();
      setSession(null);
    }
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      loading,
      refreshSession,
      setSessionInfo: setSession,
      logout,
    }),
    [session, loading, refreshSession, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside an AuthProvider.");
  }
  return ctx;
}
