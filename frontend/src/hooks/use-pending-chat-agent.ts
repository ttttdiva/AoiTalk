"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { safeSessionStorage } from "@/lib/safe-storage";

export const PENDING_CHAT_AGENT_KEY = "aoitalk-chat-pending-agent";

const subscribeToHydration = () => () => {};
const getHydrated = () => true;
const getServerHydrated = () => false;

type SyncScope = {
  hydrated: boolean;
  activeSessionId: string | null;
  agentQueryId: string | null;
};

/**
 * 空の新規 Chat で選んだ Agent（次に作成される session へ紐付ける意図）。
 *
 * - サーバーと最初のクライアント描画は同一にするため、初期値は URL の
 *   `agent_id` だけにする。タブ単位の保存値（sessionStorage）は hydration 後に
 *   反映し、明示的な URL Agent が常に優先される。
 * - 既存 session を開いている間は保存値を破棄しない。同期するのは空の新規
 *   Chat のときだけで、`activeSessionId` か `agentQueryId` が変わるたびに
 *   `URL Agent || 保存値` へ戻す。
 * - 選択は同じタブの再読込で残し、作成が確定して null にされた時点で消す。
 */
export function usePendingChatAgent({
  activeSessionId,
  agentQueryId,
}: {
  activeSessionId: string | null;
  agentQueryId: string | null;
}): {
  pendingAgentId: string | null;
  setPendingAgentId: (next: string | null) => void;
} {
  const hydrated = useSyncExternalStore(
    subscribeToHydration,
    getHydrated,
    getServerHydrated,
  );
  const [pendingAgentId, setPendingAgentId] = useState<string | null>(
    agentQueryId,
  );
  const [syncedScope, setSyncedScope] = useState<SyncScope>({
    hydrated: false,
    activeSessionId,
    agentQueryId,
  });

  // props との同期は render 中の state 調整で行い、effect 内の setState を避ける。
  // hydration 前は保存値を読まない（サーバー描画との不一致を避ける）。
  if (
    hydrated &&
    (!syncedScope.hydrated ||
      syncedScope.activeSessionId !== activeSessionId ||
      syncedScope.agentQueryId !== agentQueryId)
  ) {
    setSyncedScope({ hydrated, activeSessionId, agentQueryId });
    if (!activeSessionId) {
      const nextAgentId =
        agentQueryId ||
        safeSessionStorage.getItem(PENDING_CHAT_AGENT_KEY)?.trim() ||
        null;
      if (nextAgentId !== pendingAgentId) setPendingAgentId(nextAgentId);
    }
  }

  // hydration 後の同期が保存値を読み終えるまでは、保存値を書き換えない。
  useEffect(() => {
    if (!hydrated) return;
    if (pendingAgentId) {
      safeSessionStorage.setItem(PENDING_CHAT_AGENT_KEY, pendingAgentId);
    } else {
      safeSessionStorage.removeItem(PENDING_CHAT_AGENT_KEY);
    }
  }, [hydrated, pendingAgentId]);

  return { pendingAgentId, setPendingAgentId };
}
