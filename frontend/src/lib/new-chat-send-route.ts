import type { SessionMainRoute } from "@/lib/chat-llm-settings";
import {
  hasExplicitSessionRoute,
  normalizeRouteFragment,
} from "@/lib/chat-session-route";
import {
  getPendingNewChatLlmSettings,
  hydratePendingNewChatLlmSettings,
  type PendingNewChatLlmSettingsSnapshot,
} from "@/lib/new-chat-llm-settings-store";

/**
 * "pending": the user picked a model for this new chat; the conversation is created with that one route.
 * "auto" (おまかせ): no pick; the conversation is created without a route and the agent's route answers.
 */
export type NewChatSendRoute =
  | { route: SessionMainRoute; source: "pending" }
  | { route: null; source: "auto" };

export type NewChatSendRouteErrorCode = "partial_pending";

export class NewChatSendRouteError extends Error {
  readonly code: NewChatSendRouteErrorCode;

  constructor(code: NewChatSendRouteErrorCode, message: string, cause?: unknown) {
    super(message, cause === undefined ? undefined : { cause });
    this.name = "NewChatSendRouteError";
    this.code = code;
  }
}

function hasAnyRouteField(route: SessionMainRoute | null | undefined): boolean {
  const normalized = normalizeRouteFragment(route);
  return Boolean(normalized.provider || normalized.model || normalized.effort);
}

function normalizeExplicitRoute(route: SessionMainRoute): SessionMainRoute {
  const normalized = normalizeRouteFragment(route);
  return {
    provider: normalized.provider,
    model: normalized.model,
    ...(normalized.effort ? { effort: normalized.effort } : {}),
    ...(normalized.billing ? { billing: normalized.billing } : {}),
  };
}

/**
 * Resolve the route that a normal new-chat send may use.
 *
 * A complete pending route is the captured user intent and is sent as the
 * conversation's route. Without one the conversation is created without a
 * route (おまかせ): the server answers with the agent's route and never stamps
 * a default or a previously used model onto the conversation.
 */
export function resolveNewChatSendRoute(
  userId?: string | null,
  submittedPendingSnapshot?: PendingNewChatLlmSettingsSnapshot,
): NewChatSendRoute {
  // A New Chat submit captures its owner-scoped route before ChatComposer
  // clears the draft. When provided, that snapshot is the send's route
  // authority; rehydrating the mutable store here would read the cleared draft.
  if (!submittedPendingSnapshot) {
    hydratePendingNewChatLlmSettings(userId);
  }
  const pendingRoute = submittedPendingSnapshot
    ? submittedPendingSnapshot.settings.main_route
    : getPendingNewChatLlmSettings(userId).main_route;

  if (hasAnyRouteField(pendingRoute)) {
    if (!hasExplicitSessionRoute(pendingRoute)) {
      throw new NewChatSendRouteError(
        "partial_pending",
        "選択中の Provider / Model が未確定です。設定を確認してから再試行してください。",
      );
    }
    return {
      route: normalizeExplicitRoute(pendingRoute ?? {}),
      source: "pending",
    };
  }

  return { route: null, source: "auto" };
}
