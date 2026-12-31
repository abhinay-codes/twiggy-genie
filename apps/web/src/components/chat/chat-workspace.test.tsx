import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "./chat-workspace";
import { CHAT_TAB_STORAGE_KEY } from "@/lib/chat/presentation";

const mockReplace = vi.fn();
const mockRouter = { replace: mockReplace, push: vi.fn(), refresh: vi.fn() };
const mockSetSessionInfo = vi.fn();
const mockRefreshCart = vi.fn(async () => null);

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
}));

vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ setSessionInfo: mockSetSessionInfo }),
}));

vi.mock("@/components/commerce/cart-provider", () => ({
  useCart: () => ({ refreshCart: mockRefreshCart }),
}));

const CONV_ID = "11111111-1111-4111-8111-111111111111";

function jsonResp(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("ChatWorkspace", () => {
  beforeEach(() => {
    mockReplace.mockReset();
    mockSetSessionInfo.mockReset();
    mockRefreshCart.mockReset();
  });

  it("submits messages, displays clarification state, and stores only minimal transcript in sessionStorage", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResp({
        conversation_id: CONV_ID,
        response: "Which city should I search in?",
        workflow_status: "awaiting_clarification",
        intent: "clarify",
        needs_clarification: true,
        selected_restaurant: null,
        restaurants: [],
        dishes: [],
        cart: null,
        checkout_preview: null,
        pending_confirmation: null,
        order: null,
      }),
    );

    const user = userEvent.setup();
    render(<ChatWorkspace />);

    await user.type(screen.getByLabelText("Message Genie"), "Find restaurants");
    await user.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByText("Which city should I search in?")).toBeInTheDocument();
    expect(screen.getAllByText("Clarification needed").length).toBeGreaterThanOrEqual(1);
    expect(fetchSpy).toHaveBeenCalledWith(
      "/api/chat",
      expect.objectContaining({ method: "POST" }),
    );

    const saved = JSON.parse(window.sessionStorage.getItem(CHAT_TAB_STORAGE_KEY) ?? "{}");
    expect(saved.conversationId).toBe(CONV_ID);
    expect(saved.messages).toHaveLength(2);
    expect(JSON.stringify(saved)).not.toContain("confirmation_token");
    expect(JSON.stringify(saved)).not.toContain("access_token");
  });

  it("renders confirmation buttons, suppresses blind Retry on 504 mutation timeout, and clears chat on New conversation", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResp({
          conversation_id: CONV_ID,
          response: "Checkout preview ready.",
          workflow_status: "awaiting_order_confirm",
          intent: "checkout",
          needs_clarification: false,
          selected_restaurant: null,
          restaurants: [],
          dishes: [],
          cart: null,
          checkout_preview: {
            preview_id: "p-1",
            restaurant_name: "Chaat Hub",
            items: [{ dish_id: "D1", dish_name: "Chaat", quantity: 1, line_total: 180 }],
            subtotal: 180,
            delivery_fee: 0,
            tax_amount: 0,
            total_amount: 180,
            currency: "INR",
            eta_minutes: 25,
          },
          pending_confirmation: {
            kind: "normal_order",
            preview_id: "p-1",
            order_id: null,
            total_amount: 180,
            expires_at: null,
          },
          order: null,
        }),
      )
      .mockResolvedValueOnce(
        jsonResp(
          { detail: "Timed out", code: "CHAT_TIMEOUT" },
          504,
        ),
      );

    window.sessionStorage.setItem("other_tab_key", "keep");
    const user = userEvent.setup();
    render(<ChatWorkspace />);

    await user.click(screen.getByRole("button", { name: "Show my current cart" }));
    expect(await screen.findByText("Not placed yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Confirm" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "No, cancel" })).toBeInTheDocument();

    // Ambiguous timeout on Confirm must NOT expose a blind Retry button.
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/do not retry automatically/i);
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Check orders" })).toHaveAttribute("href", "/orders");

    // Verify New conversation clears only the chat key.
    await user.click(screen.getByRole("button", { name: /new conversation/i }));
    await waitFor(() => {
      const saved = JSON.parse(window.sessionStorage.getItem(CHAT_TAB_STORAGE_KEY) ?? "{}");
      expect(saved.conversationId).toBeNull();
      expect(saved.messages).toEqual([]);
    });
    expect(window.sessionStorage.getItem("other_tab_key")).toBe("keep");
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it("removes duplicate optimistic bubble and keeps Retry for non-mutation errors", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResp({ detail: "Busy", code: "CONVERSATION_BUSY" }, 409),
    );
    const user = userEvent.setup();
    render(<ChatWorkspace />);

    await user.type(screen.getByLabelText("Message Genie"), "Show vegetarian restaurants");
    await user.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/finishing your previous turn/i);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByLabelText("Message Genie")).toHaveValue("Show vegetarian restaurants");
  });
});
