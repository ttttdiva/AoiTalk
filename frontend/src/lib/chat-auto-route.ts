/**
 * おまかせ（窓口の経路）の言葉: the chat model picker's 「おまかせ」 row and the chip's hover text. Names come from the
 * same function as the note under a reply that came from another route; model and effort names are not translated.
 */
import type { AutoRoute, AutoRouteCandidate } from "@/lib/chat-llm-settings";
import { routeFallbackEndLabel } from "@/lib/route-fallback";

type CatalogProviderLike = Parameters<typeof routeFallbackEndLabel>[1];

/** 「OpenAI API · GPT-5.6 Sol xhigh」; the free team's shared pool is 「Free Team の共有枠 · 〈id〉」. */
export function autoRouteCandidateLabel(candidate: AutoRouteCandidate, providers?: CatalogProviderLike): string {
  if (candidate.kind === "pool") return `Free Team の共有枠 · ${candidate.pool_id ?? ""}`;
  const name = routeFallbackEndLabel({ provider: candidate.provider ?? "", model: candidate.model ?? "" }, providers);
  return candidate.effort ? `${name} ${candidate.effort}` : name;
}

/**
 * The panel's row: 「おまかせ（窓口の経路: 通常 4 本 → 予備 5 本）」. Without the agent's route: on おまかせ it is the
 * global model that answers; a conversation with its own model is not told the route (the server sends it only on
 * おまかせ), so the row names it without the counts.
 */
export function autoRouteRowLabel(route: AutoRoute | null, active = true): string {
  if (!route) return active ? "おまかせ（全体の既定のモデル）" : "おまかせ（窓口の経路）";
  const primary = Math.min(route.primary_count, route.candidates.length);
  const fallback = route.candidates.length - primary;
  return fallback > 0
    ? `おまかせ（窓口の経路: 通常 ${primary} 本 → 予備 ${fallback} 本）`
    : `おまかせ（窓口の経路: 通常 ${primary} 本）`;
}

/** The おまかせ row's sub line: 「窓口の経路: 通常 4 本 → 予備 5 本」 (the row's main line is just 「おまかせ」). */
export function autoRouteRowSub(route: AutoRoute | null, active = true): string | null {
  if (!route) return active ? "全体の既定のモデル" : "窓口の経路";
  const primary = Math.min(route.primary_count, route.candidates.length);
  const fallback = route.candidates.length - primary;
  return fallback > 0
    ? `窓口の経路: 通常 ${primary} 本 → 予備 ${fallback} 本`
    : `窓口の経路: 通常 ${primary} 本`;
}

/** The hover text: 「窓口の経路: 1. … → 2. … ／ 予備: …, …」. */
export function autoRouteTitle(route: AutoRoute, providers?: CatalogProviderLike): string {
  const primary = Math.min(route.primary_count, route.candidates.length);
  const usual = route.candidates
    .slice(0, primary)
    .map((candidate, index) => `${index + 1}. ${autoRouteCandidateLabel(candidate, providers)}`)
    .join(" → ");
  const spare = route.candidates.slice(primary).map((candidate) => autoRouteCandidateLabel(candidate, providers));
  return spare.length ? `窓口の経路: ${usual} ／ 予備: ${spare.join(", ")}` : `窓口の経路: ${usual}`;
}
