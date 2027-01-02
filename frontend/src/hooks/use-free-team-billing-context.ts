"use client";

import { useMemo } from "react";
import useSWR from "swr";
import { useOpenAiFreeModels } from "@/hooks/use-openai-free-models";
import { pyFetch } from "@/components/settings/llm-model-section-types";
import { buildBillingContext, type BillingContext, type FreeTeamCandidate, type FreeTeamCredential, type FreeTeamQuotaPool } from "@/lib/model-role-billing";

export const FREE_TEAM_BILLING_SWR_KEY = "free-team-billing-context";

async function readContext(): Promise<BillingContext | null> {
  // Free Team credentials and quota are administrator data: anyone else just gets no context.
  try {
    const [settings, usage] = await Promise.all([
      pyFetch<{ credentials?: FreeTeamCredential[]; candidates?: FreeTeamCandidate[] }>("/free-team/settings"),
      pyFetch<{ quota_pools?: FreeTeamQuotaPool[] }>("/free-team/usage"),
    ]);
    return buildBillingContext(settings.credentials ?? [], settings.candidates ?? [], usage.quota_pools ?? []);
  } catch {
    return null;
  }
}

/**
 * The Free Team credentials that pay for a route, so a picker classifies a model (無料枠 or not) the way the
 * 言語モデル page does. Null while loading or when the user cannot read it; classification then falls back to the
 * provider permission alone.
 */
export function useFreeTeamBillingContext(active = true): BillingContext | null {
  const { data } = useSWR(active ? FREE_TEAM_BILLING_SWR_KEY : null, readContext, { shouldRetryOnError: false, revalidateOnFocus: false, dedupingInterval: 60_000 });
  // A new object once the OpenAI free model list changes, so pickers keyed on the context redraw their 無料枠 rows.
  const freeModels = useOpenAiFreeModels(active);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a new identity is the point: the list is read by the pickers
  return useMemo(() => (data ? { ...data } : null), [data, freeModels.models]);
}
