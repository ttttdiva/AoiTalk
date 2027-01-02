"use client";

import useSWR from "swr";
import { useOpenAiFreeModels } from "@/hooks/use-openai-free-models";
import { getLlmModelCatalog } from "@/lib/chat-api";
import type { ProviderBilling } from "@/lib/model-role-billing";

/** SWR key shared by every picker; the composition page revalidates it after saving. */
export const PROVIDER_BILLING_SWR_KEY = "agent-provider-billing";

/** The permissions in a model catalog that was already read (GET /llm/models `paid_route_providers`). */
export function paidRoutePermissions(catalog: unknown): ProviderBilling | null {
  const providers = (catalog as { paid_route_providers?: unknown } | null | undefined)?.paid_route_providers;
  // `paid_route_providers` (GET /llm/models) lists the providers whose paid routes may be used, for
  // every signed-in user. Without it nothing is known to be allowed, so paid choices stay hidden.
  if (!Array.isArray(providers)) return null;
  return Object.fromEntries(
    providers
      .filter((id): id is string => typeof id === "string" && id.trim() !== "")
      .map((id) => [id.trim().toLowerCase(), "paid" as const]),
  );
}

async function readProviderBilling(): Promise<ProviderBilling | null> {
  // A failed read throws (SWR keeps it as `error`); it must not look like "unknown, so allowed".
  return paidRoutePermissions(await getLlmModelCatalog());
}

/**
 * Which API providers allow paid (従量課金) routes, as the model catalog reports them
 * (`agent_jobs.provider_billing`, set in エージェント編成 › the provider's 課金). Read only while
 * `active` (a picker is open), so the chat page does not load it up front.
 */
export function useProviderBilling(active = true): { permissions: ProviderBilling | null; loading: boolean; failed: boolean } {
  const { data, error, isLoading } = useSWR(active ? PROVIDER_BILLING_SWR_KEY : null, readProviderBilling, { revalidateOnFocus: false, dedupingInterval: 30_000, errorRetryInterval: 5_000 });
  // The OpenAI 無料枠 rows depend on the free quota's model list: the permissions are handed out only once that list
  // is settled (read or failed), so every picker that keys its rows on them redraws with the final rows.
  const freeModels = useOpenAiFreeModels(active);
  const freeSettled = freeModels.status === "ready" || freeModels.status === "error";
  // When the permissions could not be read nothing is treated as allowed: paid routes and gated providers stay closed.
  const permissions = error ? {} : data ?? null;
  return { permissions: freeSettled ? permissions : null, loading: isLoading || (active && !freeSettled), failed: Boolean(error) };
}
