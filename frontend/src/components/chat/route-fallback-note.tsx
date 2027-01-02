"use client";

import useSWR from "swr";
import { Shuffle } from "lucide-react";
import { BILLING_TAG_CLASS, billingTag } from "@/components/chat/chat-model-picker";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { getLlmModelCatalog } from "@/lib/chat-api";
import { routeFallbackDisplayClass, routeFallbackSentence, type RouteFallback } from "@/lib/route-fallback";
import { cn } from "@/lib/utils";

/** The SWR key the Agent route options already use for the model catalog, so the read is shared. */
const MODEL_CATALOG_SWR_KEY = "agent-llm-models";

/**
 * One quiet line under a reply that came from the fallback route: which model could not answer, which one did,
 * and the 課金 mark of the one that did (the same mark as the model picker). Mounted only for such a reply.
 */
export function RouteFallbackNote({ fallback }: { fallback: RouteFallback }) {
  const { data: catalog } = useSWR(MODEL_CATALOG_SWR_KEY, getLlmModelCatalog, { shouldRetryOnError: false, revalidateOnFocus: false });
  const context = useFreeTeamBillingContext(true);
  const sentence = routeFallbackSentence(fallback, catalog?.providers);
  const tag = billingTag({ display: routeFallbackDisplayClass(fallback, context) });
  return (
    // Inline flow, so on a narrow screen the words wrap after the icon instead of each part taking its own line.
    <p data-testid="route-fallback-note" className="text-xs leading-5 text-muted-foreground [overflow-wrap:anywhere]">
      <Shuffle className="mr-1.5 inline-block size-3.5 align-[-2px]" aria-hidden="true" />
      {sentence}
      <span data-testid="route-fallback-billing" className={cn("ml-1.5 inline-block whitespace-nowrap rounded-full px-1.5 leading-5", BILLING_TAG_CLASS[tag.tone] ?? BILLING_TAG_CLASS.local)}>{tag.label}</span>
    </p>
  );
}
