"use client";

import { useMemo } from "react";
import { useAgentRun } from "@/hooks/use-agent-run";
import type { ConversationMessage, ConversationSession } from "@/lib/chat-api";
import {
  normalizeChatResources,
  type ChatResource,
} from "@/lib/chat-resource-normalizer";

/**
 * Session resources (split out of RelatedInformationPanel): everything
 * `normalizeChatResources` derives except tasks — attachments, mentions,
 * session links and the AgentRun's resource_mutations. The only network
 * source is the shared AgentRun store; message-derived counts are always
 * computed locally.
 */
export function useSessionResources({
  session,
  projectName,
  messages,
  agentRunId,
  active = true,
  live = false,
}: {
  session?: ConversationSession | null;
  projectName?: string | null;
  messages?: ConversationMessage[];
  agentRunId?: string | null;
  /** The rail is live: the AgentRun may be read / polled. */
  active?: boolean;
  /** The resources tab is shown while generation is running: poll. */
  live?: boolean;
}): { resources: ChatResource[]; agentRun: ReturnType<typeof useAgentRun>["run"] } {
  const { run: agentRun } = useAgentRun(active ? agentRunId ?? null : null, {
    poll: Boolean(active && live && agentRunId),
  });
  const resources = useMemo(
    () =>
      normalizeChatResources({
        session: session ?? null,
        projectName: projectName ?? null,
        messages: messages ?? [],
        relatedTasks: [],
        agentRun,
      }).filter((resource) => resource.kind !== "task"),
    [agentRun, messages, projectName, session],
  );
  return { resources, agentRun };
}
