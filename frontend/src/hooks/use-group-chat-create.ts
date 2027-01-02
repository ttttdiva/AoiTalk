"use client";

import { useCallback } from "react";
import type { useRouter } from "next/navigation";
import { chatApi } from "@/lib/chat-api";
import type { ConversationMessage, ConversationSession } from "@/lib/chat-api";
import { navigateChatSessionInPlace } from "@/lib/chat-navigation";
import type { createTimelineStore } from "@/lib/chat-timeline";

type UseGroupChatCreateArgs = {
  router: ReturnType<typeof useRouter>;
  activateSession: (sessionId: string) => void;
  addSession: (session: ConversationSession) => void;
  upsertSession: (session: ConversationSession) => void;
  timelineStore: ReturnType<typeof createTimelineStore>;
};

/**
 * グループチャット作成を担うフック。
 * `page.tsx` 由来のロジックを挙動不変で移設したもの（`use-chat-messaging` の内部から呼ぶ）。
 * 依存配列は元コードと同一に保つ。
 */
export function useGroupChatCreate({
  router,
  activateSession,
  addSession,
  upsertSession,
  timelineStore,
}: UseGroupChatCreateArgs) {
  // ─── グループチャット作成 ───
  // 失敗時は例外を呼び出し元へ伝える。ダイアログ側が await し、
  // 成功時だけ閉じ、失敗時は選択を保持して理由を表示する。
  const handleCreateGroupChat = useCallback(
    async (
      characterNames: string[],
      projectId?: string,
      userIds?: string[],
      agentIds?: string[],
    ): Promise<void> => {
      const data = await chatApi.createGroupSession(
        characterNames,
        projectId,
        userIds,
        agentIds,
      );
      const session = data.session;
      addSession(session);
      upsertSession(session);

      // first_messages があれば初期メッセージとして追加
      if (data.first_messages && data.first_messages.length > 0) {
        const initialMsgs: ConversationMessage[] = data.first_messages.map(
          (fm, idx) => ({
            id: fm.id ?? `group-init-${Date.now()}-${idx}`,
            session_id: session.id,
            role: "assistant" as const,
            content: fm.content,
            metadata: {
              character_name: fm.character_name,
              character_slug: fm.character_slug,
            },
            created_at: fm.created_at ?? new Date().toISOString(),
            parent_message_id: null,
            branch_index: 0,
            is_active_branch: true,
          }),
        );
        initialMsgs.forEach((message, index) => {
          const first = data.first_messages![index];
          timelineStore.dispatch(first.id && first.created_at ? { type: "applyEvent", message } : { type: "localMessage", message, replaceOnSnapshot: true });
        });
      }

      activateSession(session.id);
      const href = `/chat?s=${encodeURIComponent(session.id)}`;
      if (!navigateChatSessionInPlace(href)) {
        router.push(href);
      }
    },
    [activateSession, addSession, router, timelineStore, upsertSession],
  );

  return { handleCreateGroupChat };
}
