"use client";
import useSWR from "swr";
import { getLlmModelCatalog } from "@/lib/chat-api";
import { agentRequest } from "@/lib/agents-api";
import type { ModelRoute } from "@/lib/model-roles-api";
import { paidRoutePermissions } from "@/hooks/use-provider-billing";
import { useOpenAiFreeModels } from "@/hooks/use-openai-free-models";

export function useRouteOptions() {
  const models = useSWR("agent-llm-models", getLlmModelCatalog, { shouldRetryOnError: false, revalidateOnFocus: false });
  const pools = useSWR("agent-free-team-pools", () => agentRequest<{ profile?: { pools?: Record<string, unknown> } }>("/api/free-team/settings"), { shouldRetryOnError: false, revalidateOnFocus: false });
  // Which providers allow paid (従量課金) OpenAI / OpenRouter routes, from the same catalog; until known, paid choices stay hidden.
  // Handed out once the OpenAI free model list is settled, so the OpenAI 無料枠 choices are drawn from the final list.
  const freeModels = useOpenAiFreeModels();
  const permissions = freeModels.status === "ready" || freeModels.status === "error" ? paidRoutePermissions(models.data) : null;
  return { models, pools, permissions, providers: (models.data?.providers ?? []).filter(provider => provider.selection_kind !== "routing_profile"), poolIds: Object.keys(pools.data?.profile?.pools ?? {}) };
}
/** The paid route of an OpenAI / OpenRouter model is `llm:<provider>/<model>#paid`, a value of its own. */
export function routeValue(route: ModelRoute | null | undefined): string { return !route ? "" : route.kind === "pool" ? `pool:${route.pool_id}` : `llm:${route.provider}/${route.model}${route.billing === "paid" ? "#paid" : ""}`; }
export function parseRoute(value: string): ModelRoute | null {
  if (value.startsWith("pool:")) return { kind: "pool", pool_id: value.slice(5) };
  if (!value.startsWith("llm:")) return null;
  const paid = value.endsWith("#paid");
  const [provider, ...rest] = value.slice(4, paid ? -5 : undefined).split("/");
  return provider && rest.length ? { kind: "llm", provider, model: rest.join("/"), ...(paid ? { billing: "paid" as const } : {}) } : null;
}
