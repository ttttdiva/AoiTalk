"use client";

import Link from "next/link";
import useSWR from "swr";
import { Bot, ChevronRight } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { HelpPopover } from "@/components/ui/help-popover";
import { pyFetch, type LlmModelCatalogResponse } from "./llm-model-section-types";
import { resolveEffectiveModelId, resolveEffectiveProviderId } from "@/lib/llm-provider-visibility";

export const LLM_MODEL_PATH = "/settings/llm-model";
export type LlmModelPageTab = "roles" | "base" | "routing" | "privacy" | "free-team";
export const llmModelHref = (tab?: LlmModelPageTab) => tab && tab !== "roles" ? `${LLM_MODEL_PATH}?tab=${tab}` : LLM_MODEL_PATH;

/** The few values the closed row and the page header show, all from the model catalog. */
export function summarizeLlmCatalog(catalog: LlmModelCatalogResponse) {
  const provider = resolveEffectiveProviderId(catalog.deployment) || catalog.current?.provider || "";
  const model = resolveEffectiveModelId(catalog.deployment) || catalog.current?.model || "";
  const usable = catalog.providers.filter((item) => item.available !== false && item.disabled !== true && item.unavailable !== true);
  const failed = catalog.providers.filter((item) => typeof item.error === "string" && item.error.trim() !== "");
  // Show the catalog's display names (「OpenRouter · NVIDIA: Nemotron 3 Ultra (free)」); fall back to the ids.
  const providerEntry = catalog.providers.find((item) => item.id === provider);
  const modelEntry = [...(providerEntry?.models ?? []), ...(providerEntry?.chat_models ?? [])].find((item) => item.id === model);
  const main = [providerEntry?.label || provider, modelEntry?.label || model].filter(Boolean).join(" · ");
  return { main, mainIds: [provider, model].filter(Boolean).join(" / "), usableCount: usable.length, failed: failed.map((item) => item.label || item.id) };
}

export function LlmModelSummary({ catalog, loading = false, error = false, withHelp = false }: { catalog: LlmModelCatalogResponse | null | undefined; loading?: boolean; error?: boolean; /** The page header (not the row link) explains the count with a 「?」. */ withHelp?: boolean }) {
  if (!catalog) {
    if (error) return <Badge variant="secondary" className="text-amber-700 dark:text-amber-400">モデルの一覧を読み込めませんでした</Badge>;
    return loading ? <Badge variant="secondary">読み込み中…</Badge> : null;
  }
  const summary = summarizeLlmCatalog(catalog);
  return <span className="flex min-w-0 flex-wrap items-center gap-1.5" data-llm-model-summary>
    {summary.main && <Badge variant="secondary" className="min-w-0 max-w-[280px] shrink justify-start" data-route-ids={summary.mainIds}><span className="truncate">主モデル {summary.main}</span></Badge>}
    <span className="inline-flex items-center gap-0.5">
      <Badge variant="secondary">モデルの提供元 {summary.usableCount}</Badge>
      {withHelp && <HelpPopover label="モデルの提供元の数">モデルの一覧を出せる提供元の数です。エージェント編成の「使える」は担当（実行手段）の数なので、数え方が違います。</HelpPopover>}
    </span>
    {summary.failed.length > 0 && <Badge variant="secondary" className="text-amber-700 dark:text-amber-400" title={`候補を取得できなかった提供元: ${summary.failed.join("、")}`}>候補の取得失敗 {summary.failed.length}</Badge>}
  </span>;
}

/** Shared cache for the catalog summary: the row and the page read the same server-cached list. */
export const LLM_SUMMARY_SWR_KEY = "settings/llm-model-summary";
const loadSummary = () => pyFetch<LlmModelCatalogResponse>("/llm/models");

export function LlmModelHelp() {
  return <>
    <p>会話・仕事に使うモデルの一覧と、提供元の接続、ローカルモデル、画像や音声の認識、生成に使うモデルを、専用のページでまとめて設定します。</p>
    <p>会話と仕事にどのモデルを使うかは、エージェント編成で決めます。</p>
  </>;
}

/** 設定 › 言語モデル: the state in one line and the way into the dedicated page. */
export function LlmModelSettingsRow() {
  const { data, error, isLoading } = useSWR(LLM_SUMMARY_SWR_KEY, loadSummary, { revalidateOnFocus: false, shouldRetryOnError: false, dedupingInterval: 60_000 });
  return <Card size="sm" className="rounded-md border-border dark:border-[#333335] bg-card dark:bg-[#1a1a1b] py-0" data-llm-model-row>
    <div className="flex min-h-10 items-stretch gap-1">
      <Link href={LLM_MODEL_PATH} data-settings-target-activation="llm-model" className="llm-row-link flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-left text-sm font-semibold transition-colors hover:bg-muted dark:hover:bg-[#242426]">
        <Bot className="size-4 shrink-0" aria-hidden="true" />
        <span className="shrink-0">言語モデル</span>
        <span className="order-3 flex w-full min-w-0 pl-6 font-normal sm:order-none sm:w-auto sm:flex-1 sm:pl-0"><LlmModelSummary catalog={data} loading={isLoading} error={Boolean(error)} /></span>
        <span className="ml-auto inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border px-2 py-0.5 text-xs font-medium">開く<ChevronRight className="size-3.5" aria-hidden="true" /></span>
      </Link>
      <span className="flex shrink-0 items-center self-center pr-2">
        <HelpPopover label="言語モデル"><LlmModelHelp /></HelpPopover>
      </span>
    </div>
  </Card>;
}
