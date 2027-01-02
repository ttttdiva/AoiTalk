import { getSession } from "@/lib/auth";
import { LlmModelPage } from "@/components/settings/llm-model-page";
import type { LlmModelPageTab } from "@/components/settings/llm-model-summary";

const TABS: readonly LlmModelPageTab[] = ["roles", "base", "routing", "privacy", "free-team"];
const parseTab = (value: unknown): LlmModelPageTab =>
  typeof value === "string" && (TABS as readonly string[]).includes(value) ? value as LlmModelPageTab : "roles";

/** 設定 › 言語モデル。接続・ローカル・認識・生成をまとめた専用ページ。 */
export default async function LlmModelSettingsPage({ searchParams }: { searchParams: Promise<{ tab?: string | string[] }> }) {
  const user = await getSession();
  const tab = (await searchParams).tab;
  return <LlmModelPage initialAdmin={user?.role === "admin"} initialTab={parseTab(tab)} />;
}
