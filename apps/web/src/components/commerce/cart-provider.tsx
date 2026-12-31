"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { CartResponse } from "@/types/api";

interface CartContextValue {
  cart: CartResponse | null;
  itemCount: number;
  loading: boolean;
  setCart: (cart: CartResponse | null) => void;
  refreshCart: () => Promise<CartResponse | null>;
}

const CartContext = createContext<CartContextValue | null>(null);

export function CartProvider({ children }: { children: React.ReactNode }) {
  const { session, loading: authLoading } = useAuth();
  const [cart, setCart] = useState<CartResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const refreshCart = useCallback(async (): Promise<CartResponse | null> => {
    if (!session) {
      setCart(null);
      return null;
    }
    setLoading(true);
    try {
      const res = await apiFetch<CartResponse>("/api/cart");
      setCart(res.data);
      return res.data;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setCart(null);
      }
      return null;
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    if (authLoading) return;
    if (!session) {
      setCart(null);
      return;
    }
    void refreshCart();
  }, [session, authLoading, refreshCart]);

  const itemCount = useMemo(
    () => cart?.items.reduce((sum, item) => sum + item.quantity, 0) ?? 0,
    [cart],
  );

  const value = useMemo<CartContextValue>(
    () => ({ cart, itemCount, loading, setCart, refreshCart }),
    [cart, itemCount, loading, refreshCart],
  );

  return <CartContext.Provider value={value}>{children}</CartContext.Provider>;
}

export function useCart(): CartContextValue {
  const ctx = useContext(CartContext);
  if (!ctx) {
    throw new Error("useCart must be used inside a CartProvider.");
  }
  return ctx;
}
