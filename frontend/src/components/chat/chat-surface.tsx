import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

// Both chat transports share the same presentation primitives. Transport,
// generation controls and supported actions remain with their own adapters.
export const CHAT_MESSAGE_COLUMN = "chat-viewport-center mx-auto w-full max-w-5xl px-6 py-6";
export const CHAT_COMPOSER_COLUMN = "chat-viewport-center mx-auto w-full max-w-5xl space-y-2";
export const CHAT_COMPOSER_FRAME = "@container/composer rounded-xl border border-input bg-card shadow-sm focus-within:border-ring";
export const CHAT_ASSISTANT_BODY = "min-w-0 max-w-full overflow-hidden rounded-none border-0 bg-transparent px-0 py-0 text-[14px] leading-6 text-on-surface [overflow-wrap:anywhere] prose-sm";

export function ChatUserBubble({ className, ...props }: ComponentProps<"div">) {
  return <div {...props} className={cn("min-w-0 max-w-full rounded-md rounded-br-sm border border-border-subtle bg-surface-container-low px-4 py-3 text-sm text-on-surface shadow-none whitespace-pre-wrap [overflow-wrap:anywhere]", className)} />;
}

export function ChatAssistantBody({ className, ...props }: ComponentProps<"div">) {
  return <div {...props} className={cn(CHAT_ASSISTANT_BODY, className)} />;
}
