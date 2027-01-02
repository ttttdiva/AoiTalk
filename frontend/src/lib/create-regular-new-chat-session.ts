import {
  chatApi,
  createStableClientSessionId,
  type ConversationSession,
} from "@/lib/chat-api";
import type { SessionLlmSettingsResponse } from "@/lib/chat-llm-settings";
import {
  applyPendingNewChatLlmSettingsToSession,
  getPendingNewChatLlmSettings,
  hydratePendingNewChatLlmSettings,
} from "@/lib/new-chat-llm-settings-store";
import { hasExplicitSessionRoute } from "@/lib/chat-session-route";
import { PendingLlmHandoffError } from "@/lib/chat-session-route-handoff";

export type CreateRegularNewChatSessionInput = {
  characterName: string;
  projectId?: string;
  userId?: string | null;
  /** Optional canonical Operations Agent selected for the new session. */
  agentId?: string | null;
};

export type CreateRegularNewChatSessionResult = {
  session: ConversationSession;
  /** Null for an Agent-bound or おまかせ creation: there is no route handoff. */
  settings: SessionLlmSettingsResponse | null;
};

/**
 * History / Quick Panel の「＋ 新規会話」。
 * Character-only Chat は新しい会話の下書きでモデルを選んでいればその 1 本で作り、
 * session-settings handoff が成功するまで `/chat?s=` へ渡さない。選んでいなければ
 * 経路を送らずに作る（おまかせ: 窓口の Agent の経路で答える）。Agent-bound Chat は
 * canonical Agent create を正本とし、human route handoff を行わない。
 */
export async function createRegularNewChatSession({
  characterName,
  projectId,
  userId,
  agentId,
}: CreateRegularNewChatSessionInput): Promise<CreateRegularNewChatSessionResult> {
  const normalizedAgentId = agentId?.trim() || null;
  if (normalizedAgentId) {
    const created = await chatApi.createSession(
      characterName,
      projectId,
      undefined,
      null,
      undefined,
      normalizedAgentId,
      createStableClientSessionId(),
    );
    return { session: created.session, settings: null };
  }

  hydratePendingNewChatLlmSettings(userId);
  const picked = getPendingNewChatLlmSettings(userId).main_route;
  if (!hasExplicitSessionRoute(picked) || !picked) {
    const created = await chatApi.createSession(
      characterName,
      projectId,
      undefined,
      null,
      undefined,
    );
    return { session: created.session, settings: null };
  }
  const route = { ...picked };

  const created = await chatApi.createSession(
    characterName,
    projectId,
    undefined,
    null,
    route,
  );

  let applied: SessionLlmSettingsResponse | null;
  try {
    applied = await applyPendingNewChatLlmSettingsToSession(
      created.session.id,
      userId,
      route,
    );
  } catch (error) {
    if (error instanceof PendingLlmHandoffError) throw error;
    throw new PendingLlmHandoffError(
      error instanceof Error
        ? error.message
        : "選んだ Provider / Model をセッションへ確定できませんでした。",
    );
  }
  if (!applied) {
    throw new PendingLlmHandoffError(
      "選んだ Provider / Model をセッションへ確定できませんでした。",
    );
  }

  return { session: created.session, settings: applied };
}
