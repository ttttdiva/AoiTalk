import Link from "next/link";
import { getSession } from "@/lib/auth";
import { AgentMapPage } from "@/components/settings/agent-graph/agent-map-page";
import type { AgentCompositionSelection } from "@/components/settings/agent-map/agent-map-links";

/** `?select=chat|fallback|specialty|executor:<id>`; parsed here because the links module is client-only. */
const parseSelection = (value: unknown): AgentCompositionSelection | null =>
  value === "chat" || value === "fallback" || value === "specialty" ? value : typeof value === "string" && /^executor:[a-z_]+$/.test(value) ? value as AgentCompositionSelection : null;

/** 設定 › Agent Map（Agent とつながり／経路と実行手段）。図を画面いっぱいに使う専用ページ（管理者だけ）。 */
export default async function AgentCompositionPage({ searchParams }: { searchParams: Promise<{ select?: string | string[]; view?: string | string[]; agent?: string | string[] }> }) {
  const user = await getSession();
  if (user?.role !== "admin") {
    return <section className="flex flex-col gap-3 p-6">
      <h1 className="text-lg font-semibold">Agent Map</h1>
      <p role="status" className="text-sm text-muted-foreground">管理者だけが変更できます。</p>
      <Link href="/settings" className="text-sm text-primary underline">設定に戻る</Link>
    </section>;
  }
  const params = await searchParams;
  const selection = parseSelection(params.select);
  // A link to a route / executor panel (言語モデル, 課金) opens the routes view; otherwise the Agents.
  const view = params.view === "routes" || params.view === "agents" ? params.view : selection ? "routes" : "agents";
  // `?view=agents&agent=<id>` opens Agent とつながり with that Agent selected.
  const agent = typeof params.agent === "string" && /^[\w-]{1,80}$/.test(params.agent) ? params.agent : null;
  return <AgentMapPage initialView={agent && !params.view ? "agents" : view} initialSelection={selection} initialAgent={agent} />;
}
