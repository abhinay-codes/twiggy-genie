import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "./auth-provider";
import { CHAT_TAB_STORAGE_KEY } from "@/lib/chat/presentation";

function LogoutHarness() {
  const { session, loading, logout } = useAuth();
  if (loading) return <span>loading</span>;
  return (
    <div>
      <span>{session ? session.userId : "signed-out"}</span>
      <button type="button" onClick={() => void logout()}>
        Sign out
      </button>
    </div>
  );
}

describe("AuthProvider logout cleanup", () => {
  it("clears only tg_genie_chat_tab_v1 even when backend logout fails", async () => {
    window.sessionStorage.setItem(CHAT_TAB_STORAGE_KEY, '{"conversationId":"x","messages":[]}');
    window.sessionStorage.setItem("unrelated_pref", "dark");

    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            authenticated: true,
            user_id: "user-1",
            token_scope: "api",
            expires_at: "2099-01-01T00:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockRejectedValueOnce(new TypeError("network down"));

    const user = userEvent.setup();
    render(
      <AuthProvider>
        <LogoutHarness />
      </AuthProvider>,
    );

    expect(await screen.findByText("user-1")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() => {
      expect(screen.getByText("signed-out")).toBeInTheDocument();
    });
    expect(window.sessionStorage.getItem(CHAT_TAB_STORAGE_KEY)).toBeNull();
    expect(window.sessionStorage.getItem("unrelated_pref")).toBe("dark");
  });
});
