import type { ConversationSession } from "../../types/api";

type AgentBindingProjection = Pick<ConversationSession, "agent_id" | "context">;

/** The server may bind its execution-only default without a user selecting an Agent. */
export function hasExplicitConversationAgent(session: ConversationSession | null | undefined): boolean {
  if (session?.agent_binding_pending) return true;
  const id = session?.agent_id;
  return Boolean(id && session?.context?.implicit_default_chat_agent_id !== id);
}

/**
 * The owner's default Agent that the server bound to a session whose user never
 * selected an Agent (`context.implicit_default_chat_agent_id` equals the bound
 * `agent_id`). It is a presentation-neutral execution default: the UI shows
 * "Agentなし" and a queued input that observed no Agent stays valid against it.
 * An explicit bind/unbind makes the server drop the marker.
 */
export function implicitConversationAgentId(
  session: AgentBindingProjection | null | undefined,
): string | null {
  const id = typeof session?.agent_id === "string" ? session.agent_id.trim() : "";
  if (!id) return null;
  const marker = session?.context?.implicit_default_chat_agent_id;
  return typeof marker === "string" && marker.trim() === id ? id : null;
}
