"use client";

import { useCallback, useState } from "react";
import Link from "next/link";
import { AgentMapEditor } from "@/components/settings/agent-map/agent-map-editor";
import { AgentMapOpenAgentContext, AgentMapOpenRoutesContext, type AgentCompositionSelection } from "@/components/settings/agent-map/agent-map-links";
import { AoiDotsControlSettings } from "@/components/aoidots/aoidots-control-settings";
import { AgentGraphView } from "./agent-graph-view";

export type AgentMapView = "agents" | "routes";
const VIEWS: [AgentMapView, string, string][] = [["agents", "Agent とつながり", "Agent"], ["routes", "経路と実行手段（エージェント編成）", "経路"]];

function ControlSettingsPopover() {
  const [opened, setOpened] = useState(false);
  return <details className="relative" onToggle={event => { if (event.currentTarget.open) setOpened(true); }}><summary className="cursor-pointer rounded border px-2 py-1 text-sm">AoiDots 制御設定</summary><div className="absolute left-0 top-full z-50 max-h-[70vh] w-[min(36rem,90vw)] overflow-auto rounded-lg bg-background shadow-lg">{opened && <AoiDotsControlSettings />}</div></details>;
}

/**
 * 設定 › Agent Map. One page with two views of the same map: the Agents and the lines between them (AoiDots →
 * Agent Team → Agent), and the routes and executors of the job engine (the former エージェント編成). Both stay
 * mounted after their first visit, so switching keeps each view's unsaved draft without loading the unopened tab.
 */
export function AgentMapPage({ initialView, initialSelection, initialAgent = null }: { initialView: AgentMapView; initialSelection: AgentCompositionSelection | null; /** `?agent=<id>`: the Agent selected on Agent とつながり. */ initialAgent?: string | null }) {
  const [view, setView] = useState<AgentMapView>(initialView);
  const [visited, setVisited] = useState<Record<AgentMapView, boolean>>(() => ({ agents: initialView === "agents", routes: initialView === "routes" }));
  const activateView = useCallback((next: AgentMapView) => {
    setVisited(current => current[next] ? current : { ...current, [next]: true });
    setView(next);
  }, []);
  // The Agent to select on Agent とつながり (from the address, or a link of 経路と実行手段); `key` repeats a request.
  const [focusAgent, setFocusAgent] = useState<{ id: string; key: number } | null>(() => initialAgent ? { id: initialAgent, key: 1 } : null);
  // Each view keeps its own draft: the tab of a view with unsaved changes carries a mark, seen from the other view too.
  const [dirty, setDirty] = useState<Record<AgentMapView, boolean>>({ agents: false, routes: false });
  const agentsDirty = useCallback((value: boolean) => setDirty(current => current.agents === value ? current : { ...current, agents: value }), []);
  const routesDirty = useCallback((value: boolean) => setDirty(current => current.routes === value ? current : { ...current, routes: value }), []);
  const switchView = (next: AgentMapView) => {
    activateView(next);
    try { const url = new URL(window.location.href); url.searchParams.set("view", next); url.searchParams.delete("select"); url.searchParams.delete("agent"); window.history.replaceState(window.history.state, "", url); } catch { /* the address is optional */ }
  };
  const openAgent = useCallback((id: string) => {
    activateView("agents");
    setFocusAgent(current => ({ id, key: (current?.key ?? 0) + 1 }));
    try { const url = new URL(window.location.href); url.searchParams.set("view", "agents"); url.searchParams.delete("select"); url.searchParams.set("agent", id); window.history.replaceState(window.history.state, "", url); } catch { /* the address is optional */ }
  }, [activateView]);
  // The panel to select on 経路と実行手段 (a link of Agent とつながり, e.g. the 成人向けチーム); `key` repeats a request.
  const [focusRoutes, setFocusRoutes] = useState<{ select: AgentCompositionSelection; key: number } | null>(null);
  const openRoutes = useCallback((select: AgentCompositionSelection) => {
    activateView("routes");
    setFocusRoutes(current => ({ select, key: (current?.key ?? 0) + 1 }));
    try { const url = new URL(window.location.href); url.searchParams.set("view", "routes"); url.searchParams.delete("agent"); url.searchParams.set("select", select); window.history.replaceState(window.history.state, "", url); } catch { /* the address is optional */ }
  }, [activateView]);
  const identity = <>
    <Link href="/settings#agent-composition" className="am-back" aria-label="設定に戻る">‹ 設定</Link>
    <h1>Agent Map</h1>
    <ControlSettingsPopover />
    <div className="seg ag-tabs" role="tablist" aria-label="Agent Map の見方">
      {VIEWS.map(([id, label, short]) => <button key={id} type="button" role="tab" aria-selected={view === id} aria-label={dirty[id] ? `${label}（未保存の変更あり）` : undefined} title={dirty[id] ? "この見方に未保存の変更があります" : undefined} data-dirty={dirty[id] || undefined} onClick={() => switchView(id)}><span className="tb-label">{label}</span><span className="tb-short" aria-hidden="true">{short}</span>{dirty[id] && <span className="ag-tab-dirty" aria-hidden="true" />}</button>)}
    </div>
  </>;
  return <AgentMapOpenAgentContext.Provider value={openAgent}><AgentMapOpenRoutesContext.Provider value={openRoutes}>
    {visited.agents && <AgentGraphView identity={identity} active={view === "agents"} onDirtyChange={agentsDirty} focusAgent={focusAgent} />}
    {visited.routes && <AgentMapEditor identity={identity} active={view === "routes"} initialSelection={initialSelection} focusSelection={focusRoutes} onDirtyChange={routesDirty} />}
  </AgentMapOpenRoutesContext.Provider></AgentMapOpenAgentContext.Provider>;
}
