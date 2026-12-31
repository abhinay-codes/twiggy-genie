import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AddToCartControl } from "./add-to-cart-control";
import { CheckoutWorkspace } from "./checkout-workspace";

const mockReplace = vi.fn();
const mockPush = vi.fn();
const mockRouter = { replace: mockReplace, push: mockPush, refresh: vi.fn() };
const mockSetSessionInfo = vi.fn();
const mockSetCart = vi.fn();
const mockRefreshCart = vi.fn(async () => null);
let mockCartState: {
  id: string | null;
  version: number;
  items: { dish_id: string; quantity: number }[];
} | null = null;

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
}));

vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({
    session: {
      userId: "u1",
      tokenScope: "api",
      expiresAt: "2099-01-01T00:00:00Z",
    },
    loading: false,
    setSessionInfo: mockSetSessionInfo,
  }),
}));

vi.mock("@/components/commerce/cart-provider", () => ({
  useCart: () => ({
    cart: mockCartState,
    loading: false,
    setCart: mockSetCart,
    refreshCart: mockRefreshCart,
  }),
}));

function jsonResp(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("AddToCartControl", () => {
  beforeEach(() => {
    mockCartState = { id: "c1", version: 2, items: [{ dish_id: "D001", quantity: 99 }] };
    mockSetCart.mockReset();
    mockRefreshCart.mockReset();
  });

  it("shows existing quantity and caps additions at the 100-item backend limit", () => {
    render(<AddToCartControl dishId="D001" dishName="Paneer Tikka" restaurantIsOpen={true} />);
    expect(screen.getByText(/99 already in cart/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Increase quantity" })).toBeDisabled();
  });

  it("disables ordering when restaurant is closed", () => {
    render(<AddToCartControl dishId="D001" dishName="Paneer Tikka" restaurantIsOpen={false} />);
    expect(screen.getByRole("button", { name: "Restaurant closed" })).toBeDisabled();
  });
});

describe("CheckoutWorkspace", () => {
  beforeEach(() => {
    mockReplace.mockReset();
    mockRefreshCart.mockReset();
  });

  it("displays raw backend ETA without the removed haversine warning and enforces confirmation safeguards", async () => {
    const previewBody = {
      preview_id: "11111111-1111-4111-8111-111111111111",
      confirmation_token: "tok-confirm",
      cart_id: "c1",
      cart_version: 1,
      restaurant_id: "R001",
      restaurant_name: "Chaat Hub",
      items: [
        {
          dish_id: "D001",
          dish_name: "Family Platter",
          quantity: 1,
          unit_price: 2500,
          line_total: 2500,
          veg_type: "veg",
          jain_friendly: false,
          allergens: [],
        },
      ],
      subtotal: 2500,
      delivery_fee: 0,
      tax_amount: 0,
      total_amount: 2500,
      exceeds_budget: false,
      budget_remaining: null,
      currency: "INR",
      eta_minutes: 4765,
      eta_source: "haversine",
      delivery_address: "MG Road",
      requires_high_value_confirm: true,
      high_value_confirmation_token: "tok-hv",
      confirmation_message: null,
      expires_at: new Date(Date.now() + 600_000).toISOString(),
      created_at: new Date().toISOString(),
    };

    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResp(previewBody, 201))
      .mockResolvedValueOnce(jsonResp({ detail: "Timed out" }, 504));

    const user = userEvent.setup();
    render(<CheckoutWorkspace />);

    expect(await screen.findByText("4765 min")).toBeInTheDocument();
    expect(screen.queryByText(/unusually long/i)).not.toBeInTheDocument();

    const placeBtn = screen.getByRole("button", { name: /place order/i });
    expect(placeBtn).toBeDisabled();

    // Must tick both high-value and standard confirmation checkboxes.
    const checkboxes = screen.getAllByRole("checkbox");
    expect(checkboxes).toHaveLength(2);
    await user.click(checkboxes[0]!);
    expect(placeBtn).toBeDisabled();
    await user.click(checkboxes[1]!);
    expect(placeBtn).toBeEnabled();

    // Timeout on placement must show ambiguous Order History caution and clear preview.
    await user.click(placeBtn);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /check Order History before trying again/i,
    );
    expect(screen.getByRole("link", { name: "Check Order History" })).toHaveAttribute(
      "href",
      "/orders",
    );
    expect(screen.queryByRole("button", { name: /place order/i })).not.toBeInTheDocument();
  });

  it("prevents duplicate POST /api/orders on rapid double-click", async () => {
    const previewBody = {
      preview_id: "11111111-1111-4111-8111-111111111111",
      confirmation_token: "tok-confirm",
      cart_id: "c1",
      cart_version: 1,
      restaurant_id: "R001",
      restaurant_name: "Chaat Hub",
      items: [
        {
          dish_id: "D001",
          dish_name: "Chaat",
          quantity: 1,
          unit_price: 200,
          line_total: 200,
          veg_type: "veg",
          jain_friendly: false,
          allergens: [],
        },
      ],
      subtotal: 200,
      delivery_fee: 0,
      tax_amount: 0,
      total_amount: 200,
      exceeds_budget: false,
      budget_remaining: null,
      currency: "INR",
      eta_minutes: 25,
      eta_source: "default_travel_time",
      delivery_address: "MG Road",
      requires_high_value_confirm: false,
      high_value_confirmation_token: null,
      confirmation_message: null,
      expires_at: new Date(Date.now() + 600_000).toISOString(),
      created_at: new Date().toISOString(),
    };

    let resolveOrder!: (resp: Response) => void;
    const orderPromise = new Promise<Response>((res) => {
      resolveOrder = res;
    });

    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResp(previewBody, 201))
      .mockReturnValueOnce(orderPromise);

    const user = userEvent.setup();
    render(<CheckoutWorkspace />);

    const placeBtn = await screen.findByRole("button", { name: /place order/i });
    await user.click(screen.getByRole("checkbox"));
    expect(placeBtn).toBeEnabled();

    // Fire two clicks synchronously before React commits disabled state.
    placeBtn.click();
    placeBtn.click();

    const orderCalls = fetchSpy.mock.calls.filter(([url]) => url === "/api/orders");
    expect(orderCalls).toHaveLength(1);

    resolveOrder(
      jsonResp(
        {
          id: "ord-1",
          restaurant_name: "Chaat Hub",
          status: "confirmed",
          total_amount: 200,
          eta_minutes: 25,
        },
        201,
      ),
    );
    expect(await screen.findByText(/order confirmed/i)).toBeInTheDocument();
  });
});
