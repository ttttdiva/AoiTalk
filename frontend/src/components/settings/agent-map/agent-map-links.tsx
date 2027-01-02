"use client";

import { createContext, useContext } from "react";

/** Settings places the composition page links to (the Free Team dialog opens on the 言語モデル page). */
export type SettingsLink = "llm-model" | "free-team" | "provider-usage-limits";
export const AGENT_COMPOSITION_PATH = "/settings/agent-composition";
/** `executor:<id>` opens that executor's panel (e.g. the 課金 of OpenAI / OpenRouter); `specialty`: the 成人向けチーム. */
export type AgentCompositionSelection = "chat" | "fallback" | "specialty" | `executor:${string}`;
export const agentCompositionHref = (select?: AgentCompositionSelection) => select ? `${AGENT_COMPOSITION_PATH}?select=${encodeURIComponent(select)}` : AGENT_COMPOSITION_PATH;
/** Where paid routes of OpenAI / OpenRouter are allowed: the provider's panel in エージェント編成. */
export const billingPermissionHref = (provider: string) => agentCompositionHref(`executor:${provider.toLowerCase()}`);
/** 言語モデル is its own page: its 接続・ローカル tab, or its モデル tab where the Free Team dialog opens. */
export const settingsHref = (target: SettingsLink) => target === "llm-model" ? "/settings/llm-model?tab=base" : target === "free-team" ? "/settings/llm-model?tab=free-team" : `/settings#${target}`;

/** The composition page provides the navigation (with the leave question); panels are only rendered there. */
export const AgentMapLinksContext = createContext<(target: SettingsLink) => void>(() => {});
export const useOpenSettings = () => useContext(AgentMapLinksContext);
/** Agent Map › Agent とつながり with that Agent selected. */
export const agentMapAgentHref = (agentId: string) => `${AGENT_COMPOSITION_PATH}?view=agents&agent=${encodeURIComponent(agentId)}`;
/** On the Agent Map page: switches to Agent とつながり and selects the Agent there (the other view keeps its draft). */
export const AgentMapOpenAgentContext = createContext<((agentId: string) => void) | null>(null);
export const useOpenAgent = () => useContext(AgentMapOpenAgentContext);
/** Agent Map › 経路と実行手段 with that panel selected (e.g. the 成人向けチーム). */
export const agentMapRoutesHref = (select: AgentCompositionSelection) => `${AGENT_COMPOSITION_PATH}?view=routes&select=${encodeURIComponent(select)}`;
/** On the Agent Map page: switches to 経路と実行手段 and selects that panel there (the other view keeps its draft). */
export const AgentMapOpenRoutesContext = createContext<((select: AgentCompositionSelection) => void) | null>(null);
export const useOpenRoutes = () => useContext(AgentMapOpenRoutesContext);
