"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  HelpCircle,
  Info,
  MessageSquarePlus,
  RefreshCw,
  Send,
  Sparkles,
  UtensilsCrossed,
} from "lucide-react";
import { z } from "zod";

import { useAuth } from "@/components/auth/auth-provider";
import {
  ChatCartCard,
  ChatConfirmationPrompt,
  ChatDishesList,
  ChatOrderCard,
  ChatPreviewCard,
  ChatRestaurantsList,
  ChatSelectedRestaurantChip,
} from "@/components/chat/chat-cards";
import { useCart } from "@/components/commerce/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { apiFetch } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import {
  CHAT_TAB_STORAGE_KEY,
  clearChatTabSession,
  formatIntentLabel,
  formatShortConversationId,
  getWorkflowStatusMeta,
  isPotentialOrderMutationReply,
  selectRelevantTurnCards,
  splitAssistantTextForCards,
} from "@/lib/chat/presentation";
import {
  CHAT_BFF_TIMEOUT_MS,
  CHAT_MESSAGE_MAX_LENGTH,
  narrowChatCart,
  narrowChatDishes,
  narrowChatOrder,
  narrowChatPendingConfirmation,
  narrowChatPreview,
  narrowChatRestaurant,
  narrowChatRestaurants,
  type ChatCartCardData,
  type ChatDishCardData,
  type ChatOrderCardData,
  type ChatPendingConfirmation,
  type ChatPreviewCardData,
  type ChatRestaurantCardData,
} from "@/lib/schemas/chat";
import type { ChatResponse } from "@/types/api";

const SUGGESTED_PROMPTS = [
  "Find restaurants near me",
  "Show vegetarian restaurants",
  "Recommend dishes within my budget",
  "Show my current cart",
  "Track my latest order",
] as const;

interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
}

interface UiMessage extends StoredMessage {
  workflowStatus?: string;
  intent?: string | null;
  needsClarification?: boolean;
  selectedRestaurant?: ChatRestaurantCardData | null;
  restaurants?: ChatRestaurantCardData[];
  dishes?: ChatDishCardData[];
  cart?: ChatCartCardData | null;
  preview?: ChatPreviewCardData | null;
  order?: ChatOrderCardData | null;
  pendingConfirmation?: ChatPendingConfirmation | null;
}

interface ChatErrorState {
  message: string;
  /** Whether showing a Retry button is safe (disabled on ambiguous order mutations). */
  allowRetry: boolean;
  /** Whether the conversation itself expired or disappeared and needs a reset button. */
  needsNewConversation: boolean;
  /** Whether to offer quick manual browsing/cart/orders recovery links. */
  showManualLinks: boolean;
}

const storedStateSchema = z.object({
  conversationId: z.string().uuid().nullable(),
  messages: z.array(
    z.object({
      id: z.string().min(1).max(64),
      role: z.enum(["user", "assistant"]),
      content: z.string().max(16_000),
    }),
  ),
});

function readTabSession(): {
  conversationId: string | null;
  messages: UiMessage[];
} {
  if (typeof window === "undefined") {
    return { conversationId: null, messages: [] };
  }
  try {
    const raw = window.sessionStorage.getItem(CHAT_TAB_STORAGE_KEY);
    if (!raw) return { conversationId: null, messages: [] };
    const parsed = storedStateSchema.safeParse(JSON.parse(raw));
    if (!parsed.success) {
      window.sessionStorage.removeItem(CHAT_TAB_STORAGE_KEY);
      return { conversationId: null, messages: [] };
    }
    return {
      conversationId: parsed.data.conversationId,
      messages: parsed.data.messages,
    };
  } catch {
    return { conversationId: null, messages: [] };
  }
}

function writeTabSession(
  conversationId: string | null,
  messages: UiMessage[],
): void {
  if (typeof window === "undefined") return;
  try {
    // Persist ONLY conversationId and displayable message text — zero tokens or raw state.
    const minimal: StoredMessage[] = messages.map((m) => ({
      id: m.id,
      role: m.role,
      content: m.content,
    }));
    window.sessionStorage.setItem(
      CHAT_TAB_STORAGE_KEY,
      JSON.stringify({ conversationId, messages: minimal }),
    );
  } catch {
    // Ignore storage quota or disabled sessionStorage gracefully.
  }
}

function makeMessageId(): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
}

function classifyChatError(
  err: unknown,
  isMutationReply: boolean,
): ChatErrorState {
  if (err instanceof ApiError) {
    if (err.code === "CONVERSATION_BUSY") {
      return {
        message:
          "This conversation is still finishing your previous turn. Please wait a moment before sending again.",
        allowRetry: !isMutationReply,
        needsNewConversation: false,
        showManualLinks: false,
      };
    }
    if (err.status === 409) {
      const expired = /expired/i.test(err.message);
      return {
        message: expired
          ? "This conversation has expired. Start a new conversation to continue chatting with Genie."
          : err.message || "Unable to continue this conversation right now.",
        allowRetry: false,
        needsNewConversation: expired,
        showManualLinks: expired,
      };
    }
    if (err.status === 404) {
      return {
        message:
          "This conversation could not be found. Start a new conversation to continue.",
        allowRetry: false,
        needsNewConversation: true,
        showManualLinks: true,
      };
    }
    if (err.code === "CHAT_TIMEOUT" || err.status === 504) {
      return {
        message: isMutationReply
          ? "Your confirmation timed out before Genie could confirm the result. Do not retry automatically — check your orders first to see if it went through."
          : "Genie took too long to respond. Please retry your message.",
        allowRetry: !isMutationReply,
        needsNewConversation: false,
        showManualLinks: true,
      };
    }
    if (err.status === 429) {
      return {
        message: err.retryAfterSeconds
          ? `Too many requests. Please wait ${err.retryAfterSeconds}s and try again.`
          : "Too many requests right now. Please wait a moment and try again.",
        allowRetry: !isMutationReply,
        needsNewConversation: false,
        showManualLinks: false,
      };
    }
    if (err.status === 422) {
      return {
        message: err.message || "Please check your message and try again.",
        allowRetry: false,
        needsNewConversation: false,
        showManualLinks: false,
      };
    }
    if (err.status === 502 || err.status === 503) {
      return {
        message: isMutationReply
          ? "Genie AI returned an error while handling your confirmation. Please check your orders before trying again so no duplicate order is placed."
          : "Genie AI is currently unavailable. You can still browse restaurants, manage your cart, and place orders directly.",
        allowRetry: false,
        needsNewConversation: false,
        showManualLinks: true,
      };
    }
    return {
      message: isMutationReply
        ? `${err.message || "Something went wrong."} Check your orders before retrying.`
        : err.message || "Something went wrong. Please try again.",
      allowRetry: !isMutationReply,
      needsNewConversation: false,
      showManualLinks: isMutationReply,
    };
  }
  return {
    message: isMutationReply
      ? "The connection dropped while sending your confirmation. Do not retry blindly — check your orders first to confirm whether it succeeded."
      : "Unable to reach Genie right now. Please check your connection and retry.",
    allowRetry: !isMutationReply,
    needsNewConversation: false,
    showManualLinks: isMutationReply,
  };
}

function AssistantMessageView({ message }: { message: UiMessage }) {
  const [showRaw, setShowRaw] = useState(false);

  const selection = selectRelevantTurnCards({
    intent: message.intent,
    workflowStatus: message.workflowStatus,
    needsClarification: Boolean(message.needsClarification),
    responseText: message.content,
    selectedRestaurant: message.selectedRestaurant ?? null,
    restaurants: message.restaurants ?? [],
    dishes: message.dishes ?? [],
    cart: message.cart ?? null,
    preview: message.preview ?? null,
    order: message.order ?? null,
    pendingConfirmation: message.pendingConfirmation ?? null,
  });

  const isClarification =
    Boolean(message.needsClarification) ||
    message.workflowStatus === "awaiting_clarification";
  const isReconciliation = message.workflowStatus === "awaiting_reconciliation";
  const isFailed = message.workflowStatus === "failed";

  const orderHasItems = Boolean(selection.order?.items?.length);
  const orderHasBreakdown = Boolean(
    selection.order &&
      (selection.order.subtotal !== undefined ||
        selection.order.delivery_fee !== undefined ||
        selection.order.tax_amount !== undefined),
  );
  const orderHasTimeline = Boolean(selection.order?.timeline?.length);

  const splitText = splitAssistantTextForCards(message.content, {
    restaurantsShown: selection.restaurants.length > 0,
    dishesShown: selection.dishes.length > 0,
    cartShown: selection.cart !== null,
    previewShown: selection.preview !== null,
    orderShown: selection.order !== null,
    orderHasItems,
    orderHasBreakdown,
    orderHasTimeline,
  });

  const intentLabel = formatIntentLabel(message.intent);
  const hasAnyStructuredCards =
    selection.restaurants.length > 0 ||
    selection.dishes.length > 0 ||
    selection.cart !== null ||
    selection.preview !== null ||
    selection.order !== null;

  const bubbleClasses = isClarification
    ? "max-w-[92%] rounded-2xl rounded-bl-md border border-saffron/35 border-l-4 border-l-saffron bg-saffron-soft/45 px-4 py-3 text-sm text-charcoal shadow-[var(--shadow-card)] sm:max-w-[82%]"
    : isReconciliation
      ? "max-w-[92%] rounded-2xl rounded-bl-md border border-saffron/45 border-l-4 border-l-saffron bg-saffron-soft/55 px-4 py-3 text-sm text-charcoal shadow-[var(--shadow-card)] sm:max-w-[82%]"
      : isFailed
        ? "max-w-[92%] rounded-2xl rounded-bl-md border border-berry/30 border-l-4 border-l-berry bg-berry-soft/40 px-4 py-3 text-sm text-charcoal shadow-[var(--shadow-card)] sm:max-w-[82%]"
        : "max-w-[92%] rounded-2xl rounded-bl-md border border-border bg-surface px-4 py-3 text-sm text-charcoal shadow-[var(--shadow-card)] sm:max-w-[82%]";

  return (
    <div className="flex w-full flex-col items-start gap-2.5">
      <div className={bubbleClasses}>
        {(isClarification || isReconciliation || isFailed || (intentLabel && hasAnyStructuredCards)) && (
          <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
            {isClarification && (
              <Badge tone="saffron" className="px-2 py-0.5 text-[10px]">
                <HelpCircle className="h-3 w-3" aria-hidden="true" />
                Clarification needed
              </Badge>
            )}
            {isReconciliation && (
              <Badge tone="saffron" className="px-2 py-0.5 text-[10px]">
                <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                Status check required
              </Badge>
            )}
            {isFailed && (
              <Badge tone="berry" className="px-2 py-0.5 text-[10px]">
                <AlertCircle className="h-3 w-3" aria-hidden="true" />
                Could not complete
              </Badge>
            )}
            {!isClarification && !isReconciliation && !isFailed && intentLabel && (
              <span className="text-[10px] font-bold uppercase tracking-wider text-muted">
                {intentLabel}
              </span>
            )}
          </div>
        )}

        <p className="whitespace-pre-wrap break-words leading-relaxed">
          {showRaw ? splitText.fullText : splitText.summary}
        </p>

        {splitText.hasCollapsedDetails && (
          <button
            type="button"
            onClick={() => setShowRaw((prev) => !prev)}
            className="mt-2 inline-flex items-center gap-1 text-[11px] font-semibold text-coral hover:underline"
          >
            {showRaw ? (
              <>
                <ChevronUp className="h-3 w-3" aria-hidden="true" />
                Hide text list
              </>
            ) : (
              <>
                <ChevronDown className="h-3 w-3" aria-hidden="true" />
                Show full message text
              </>
            )}
          </button>
        )}

        {isClarification && (
          <p className="mt-2 text-[11px] text-charcoal-soft">
            Reply below to continue this same conversation.
          </p>
        )}

        {(selection.showCheckOrdersLink || selection.showCartManageLink || isFailed) && (
          <div className="mt-2.5 flex flex-wrap gap-x-3 gap-y-1 border-t border-border/70 pt-2 text-xs font-semibold">
            {selection.showCheckOrdersLink && (
              <Link href="/orders" className="text-coral hover:underline">
                Check your orders
              </Link>
            )}
            {selection.showCartManageLink && (
              <Link href="/cart" className="text-coral hover:underline">
                Manage cart
              </Link>
            )}
            {isFailed && (
              <>
                <Link href="/restaurants" className="text-coral hover:underline">
                  Browse restaurants
                </Link>
                <Link href="/cart" className="text-coral hover:underline">
                  Open cart
                </Link>
                <Link href="/orders" className="text-coral hover:underline">
                  Orders
                </Link>
              </>
            )}
          </div>
        )}
      </div>

      {hasAnyStructuredCards && (
        <div className="w-full max-w-[96%] space-y-3 sm:max-w-[88%]">
          {selection.selectedRestaurant && selection.dishes.length === 0 && (
            <ChatSelectedRestaurantChip
              restaurant={selection.selectedRestaurant}
            />
          )}
          {selection.restaurants.length > 0 && (
            <ChatRestaurantsList restaurants={selection.restaurants} />
          )}
          {selection.dishes.length > 0 && (
            <ChatDishesList
              dishes={selection.dishes}
              restaurant={selection.selectedRestaurant}
            />
          )}
          {selection.cart && <ChatCartCard cart={selection.cart} />}
          {selection.preview && <ChatPreviewCard preview={selection.preview} />}
          {selection.order && <ChatOrderCard order={selection.order} />}
        </div>
      )}
    </div>
  );
}

export function ChatWorkspace() {
  const router = useRouter();
  const { setSessionInfo } = useAuth();
  const { refreshCart } = useCart();

  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [hydrated, setHydrated] = useState(false);
  const [restoredFromTab, setRestoredFromTab] = useState(false);

  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<ChatErrorState | null>(null);
  const [failedText, setFailedText] = useState<string | null>(null);

  const sendingRef = useRef(false);
  const conversationGenRef = useRef(0);
  const endRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const restored = readTabSession();
    setConversationId(restored.conversationId);
    setMessages(restored.messages);
    setRestoredFromTab(restored.messages.length > 0);
    setHydrated(true);
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    writeTabSession(conversationId, messages);
  }, [hydrated, conversationId, messages]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, sending]);

  const lastAssistant = [...messages]
    .reverse()
    .find((m) => m.role === "assistant");
  const activeWorkflowStatus = lastAssistant?.workflowStatus;
  const activeStatusMeta = getWorkflowStatusMeta(activeWorkflowStatus);
  const activePendingConfirmation = lastAssistant?.pendingConfirmation ?? null;
  const turnCount = messages.filter((m) => m.role === "user").length;

  const sendMessage = useCallback(
    async (rawText: string) => {
      const trimmed = rawText.trim();
      if (!trimmed || sendingRef.current) return;
      if (trimmed.length > CHAT_MESSAGE_MAX_LENGTH) {
        setError({
          message: `Message must be ${CHAT_MESSAGE_MAX_LENGTH} characters or fewer.`,
          allowRetry: false,
          needsNewConversation: false,
          showManualLinks: false,
        });
        return;
      }

      const requestGen = conversationGenRef.current;
      const isMutationReply = isPotentialOrderMutationReply(
        trimmed,
        activePendingConfirmation !== null ||
          activeWorkflowStatus === "awaiting_order_confirm" ||
          activeWorkflowStatus === "awaiting_high_value_confirm" ||
          activeWorkflowStatus === "awaiting_cancel_confirm",
      );

      sendingRef.current = true;
      setSending(true);
      setError(null);
      setFailedText(null);
      setInput("");

      const userMsg: UiMessage = {
        id: makeMessageId(),
        role: "user",
        content: trimmed,
      };
      setMessages((prev) => [...prev, userMsg]);

      try {
        const res = await apiFetch<ChatResponse>("/api/chat", {
          method: "POST",
          body: {
            message: trimmed,
            ...(conversationId ? { conversation_id: conversationId } : {}),
          },
          timeoutMs: CHAT_BFF_TIMEOUT_MS + 5_000,
        });

        if (conversationGenRef.current !== requestGen) {
          return;
        }

        const payload = res.data;
        setConversationId(payload.conversation_id);
        setRestoredFromTab(false);

        const cartData = narrowChatCart(payload.cart);
        const orderData = narrowChatOrder(payload.order);
        const assistantMsg: UiMessage = {
          id: makeMessageId(),
          role: "assistant",
          content: payload.response,
          workflowStatus: payload.workflow_status,
          intent: payload.intent ?? null,
          needsClarification: Boolean(payload.needs_clarification),
          selectedRestaurant: narrowChatRestaurant(payload.selected_restaurant),
          restaurants: narrowChatRestaurants(payload.restaurants),
          dishes: narrowChatDishes(payload.dishes),
          cart: cartData,
          preview: narrowChatPreview(payload.checkout_preview),
          order: orderData,
          pendingConfirmation: narrowChatPendingConfirmation(
            payload.pending_confirmation,
          ),
        };

        setMessages((prev) => [...prev, assistantMsg]);

        // Synchronize shared CartProvider only when chat returned an updated cart or order.
        if (cartData !== null || orderData !== null) {
          void refreshCart();
        }
      } catch (err) {
        if (conversationGenRef.current !== requestGen) {
          return;
        }
        if (err instanceof ApiError && err.status === 401) {
          setSessionInfo(null);
          router.replace("/login?next=/chat");
          return;
        }
        const classified = classifyChatError(err, isMutationReply);
        // Remove the failed optimistic turn so Retry never duplicates the bubble,
        // while preserving the exact text in the composer for non-mutation turns.
        setMessages((prev) => prev.filter((m) => m.id !== userMsg.id));
        if (classified.allowRetry) {
          setFailedText(trimmed);
          setInput(trimmed);
        } else if (!classified.needsNewConversation && !isMutationReply) {
          setInput(trimmed);
        }
        setError(classified);
      } finally {
        if (conversationGenRef.current === requestGen) {
          sendingRef.current = false;
          setSending(false);
          textareaRef.current?.focus();
        }
      }
    },
    [
      activePendingConfirmation,
      activeWorkflowStatus,
      conversationId,
      refreshCart,
      router,
      setSessionInfo,
    ],
  );

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void sendMessage(input);
    }
  }

  function handleNewConversation() {
    if (sendingRef.current) return;
    conversationGenRef.current += 1;
    clearChatTabSession();
    setConversationId(null);
    setMessages([]);
    setRestoredFromTab(false);
    setError(null);
    setFailedText(null);
    setInput("");
    textareaRef.current?.focus();
  }

  const charCount = input.length;
  const overLimit = charCount > CHAT_MESSAGE_MAX_LENGTH;

  return (
    <Card elevated className="flex min-h-[72vh] flex-col overflow-hidden p-0">
      {/* Workspace Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-gradient-to-r from-coral-soft via-cream to-sand px-5 py-4 sm:px-6">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-coral text-white shadow-sm">
            <Sparkles className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="font-[family-name:var(--font-display)] text-lg font-bold text-charcoal sm:text-xl">
                Genie Chat
              </h1>
              <Badge tone="coral" className="px-2 py-0.5 text-[10px]">
                AI Assistant
              </Badge>
            </div>
            <p className="text-xs text-muted">
              Discover kitchens, check menus, manage your cart, or track orders.
            </p>
          </div>
        </div>

        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={sending || (messages.length === 0 && !conversationId)}
          onClick={handleNewConversation}
        >
          <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
          New conversation
        </Button>
      </div>

      {/* Active Conversation Status Strip */}
      {(conversationId || activeStatusMeta) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-sand/55 px-5 py-2 text-[11px] text-muted sm:px-6">
          <div className="flex flex-wrap items-center gap-2">
            {activeStatusMeta && (
              <Badge
                tone={activeStatusMeta.tone}
                className="px-2 py-0.5 text-[10px]"
              >
                {activeStatusMeta.label}
              </Badge>
            )}
            {activeStatusMeta?.hint && (
              <span className="text-charcoal-soft">{activeStatusMeta.hint}</span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
            {conversationId && (
              <span className="font-mono text-[10px] text-muted">
                conv #{formatShortConversationId(conversationId)}
              </span>
            )}
            {turnCount > 0 && (
              <span>
                {turnCount} {turnCount === 1 ? "turn" : "turns"}
              </span>
            )}
            <span title="Display transcript is stored in this browser tab only. Closing the tab clears it because the backend does not expose a history replay API.">
              Tab-only transcript
            </span>
          </div>
        </div>
      )}

      {/* Transcript */}
      <div
        className="flex-1 space-y-5 overflow-y-auto bg-cream/60 px-4 py-6 sm:px-6"
        aria-live="polite"
        aria-label="Conversation transcript"
      >
        {restoredFromTab && messages.length > 0 && (
          <div className="flex items-start gap-2 rounded-xl border border-border bg-sand/70 px-3.5 py-2.5 text-xs text-charcoal-soft">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
            <span>
              Resumed your active-tab conversation. Interactive cards from earlier
              turns are not restored after a reload, and closing this tab clears
              the transcript.
            </span>
          </div>
        )}

        {messages.length === 0 && !sending ? (
          <div className="mx-auto flex max-w-xl flex-col items-center py-8 text-center">
            <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-coral-soft text-coral">
              <UtensilsCrossed className="h-7 w-7" aria-hidden="true" />
            </span>
            <h2 className="mt-4 font-[family-name:var(--font-display)] text-2xl font-bold text-charcoal">
              What are you craving today?
            </h2>
            <p className="mt-1.5 text-sm text-muted">
              Try a prompt below or type your own request. Orders always require
              your explicit confirmation in a separate turn.
            </p>
            <div className="mt-6 flex flex-wrap justify-center gap-2">
              {SUGGESTED_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  onClick={() => void sendMessage(prompt)}
                  className="rounded-full border border-border-strong bg-surface px-4 py-2 text-xs font-semibold text-charcoal transition-colors hover:border-coral hover:bg-coral-soft hover:text-coral sm:text-sm"
                >
                  {prompt}
                </button>
              ))}
            </div>
            <p className="mt-8 text-[11px] text-muted">
              Conversation transcript is kept in this browser tab only and resets
              when you start a new conversation or close the tab.
            </p>
          </div>
        ) : (
          messages.map((msg) =>
            msg.role === "user" ? (
              <div key={msg.id} className="flex flex-col items-end">
                <div className="max-w-[85%] rounded-2xl rounded-br-md bg-coral px-4 py-2.5 text-sm text-white shadow-sm sm:max-w-[75%]">
                  <p className="whitespace-pre-wrap break-words leading-relaxed">
                    {msg.content}
                  </p>
                </div>
              </div>
            ) : (
              <AssistantMessageView key={msg.id} message={msg} />
            ),
          )
        )}

        {activePendingConfirmation && !sending && (
          <div className="max-w-[96%] sm:max-w-[88%]">
            <ChatConfirmationPrompt
              pending={activePendingConfirmation}
              disabled={sending}
              onSelect={(choice) => void sendMessage(choice)}
            />
          </div>
        )}

        {sending && (
          <div className="flex items-start gap-2.5" role="status">
            <div className="inline-flex items-center gap-2 rounded-2xl rounded-bl-md border border-border bg-surface px-4 py-3 text-sm text-muted shadow-[var(--shadow-card)]">
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-bounce rounded-full bg-coral [animation-delay:0ms]"
              />
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-bounce rounded-full bg-coral [animation-delay:150ms]"
              />
              <span
                aria-hidden="true"
                className="h-2 w-2 animate-bounce rounded-full bg-coral [animation-delay:300ms]"
              />
              <span className="ml-1 text-xs font-medium">
                Genie is thinking...
              </span>
            </div>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="space-y-2.5 rounded-2xl border border-berry/25 bg-berry-soft px-4 py-3 text-sm text-berry"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <span className="inline-flex items-start gap-2">
                <AlertCircle
                  className="mt-0.5 h-4 w-4 shrink-0"
                  aria-hidden="true"
                />
                <span>{error.message}</span>
              </span>
              <div className="flex flex-wrap gap-2">
                {error.allowRetry && failedText && !sending && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => void sendMessage(failedText)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                    Retry
                  </Button>
                )}
                {error.needsNewConversation && !sending && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={handleNewConversation}
                  >
                    <MessageSquarePlus className="h-3.5 w-3.5" aria-hidden="true" />
                    Start new conversation
                  </Button>
                )}
              </div>
            </div>

            {error.showManualLinks && (
              <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-berry/15 pt-2 text-xs font-semibold">
                <Link href="/orders" className="text-berry underline-offset-2 hover:underline">
                  Check orders
                </Link>
                <Link href="/restaurants" className="text-berry underline-offset-2 hover:underline">
                  Browse restaurants
                </Link>
                <Link href="/cart" className="text-berry underline-offset-2 hover:underline">
                  Open cart
                </Link>
              </div>
            )}
          </div>
        )}

        <div ref={endRef} />
      </div>

      {/* Composer */}
      <div className="border-t border-border bg-surface px-4 py-4 sm:px-6">
        <div className="flex items-end gap-3">
          <div className="flex-1">
            <label htmlFor="genie-chat-input" className="sr-only">
              Message Genie
            </label>
            <textarea
              ref={textareaRef}
              id="genie-chat-input"
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={sending}
              maxLength={CHAT_MESSAGE_MAX_LENGTH + 50}
              placeholder={
                activeWorkflowStatus === "awaiting_clarification"
                  ? "Answer Genie's question to continue..."
                  : activePendingConfirmation
                    ? "Use the buttons above or type your confirmation..."
                    : "Ask Genie for restaurants, dishes, cart help, or order tracking..."
              }
              className="w-full resize-none rounded-2xl border border-border bg-cream px-4 py-3 text-sm text-charcoal placeholder:text-muted/70 focus-visible:border-coral disabled:opacity-60"
            />
            <div className="mt-1 flex items-center justify-between px-1 text-[11px] text-muted">
              <span>Enter to send · Shift+Enter for new line</span>
              <span className={overLimit ? "font-semibold text-berry" : ""}>
                {charCount}/{CHAT_MESSAGE_MAX_LENGTH}
              </span>
            </div>
          </div>

          <Button
            type="button"
            size="lg"
            loading={sending}
            disabled={sending || !input.trim() || overLimit}
            onClick={() => void sendMessage(input)}
            aria-label="Send message"
            className="mb-5 shrink-0"
          >
            <Send className="h-4 w-4" aria-hidden="true" />
            <span className="hidden sm:inline">Send</span>
          </Button>
        </div>
      </div>
    </Card>
  );
}
