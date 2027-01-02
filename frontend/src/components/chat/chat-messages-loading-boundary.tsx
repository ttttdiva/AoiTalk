import type { ReactNode } from "react";
import type { ConversationMessage } from "@/lib/chat-api";

/** Keep locally visible messages on screen while the current session is loading. */
export function ChatMessagesLoadingBoundary({
  sessionId,
  messages,
  loading,
  children,
}: {
  sessionId: string | null;
  messages: ConversationMessage[];
  loading: boolean;
  children: ReactNode;
}) {
  if (loading && !messages.some((message) => message.session_id === sessionId)) {
    return (
      <div className="flex flex-1 items-center justify-center bg-background">
        <div className="rounded-md border border-border-subtle bg-surface-container-low px-5 py-4 text-sm text-text-secondary">
          メッセージを読み込み中...
        </div>
      </div>
    );
  }
  return children;
}
