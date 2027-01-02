"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";
import { useState } from "react";
import { executorGroups, type ExecutorBadge, type ExecutorGroup, type ExecutorState } from "./agent-map-model";
import { BadgeChip, Gauge, StatePill } from "./agent-map-status";

export type RosterItem = {
  id: string;
  label: string;
  kind: string;
  reason?: string;
  group: ExecutorGroup;
  state: ExecutorState;
  badges: ExecutorBadge[];
  attention: boolean;
  idle: boolean;
  /** PC 作業を「作業不可」にしている（作業：コードでは使われない）。 */
  noWork?: boolean;
  quota: { percent: number | null; label: string; estimated: boolean };
};
export type RosterFilter = "all" | "attention" | "idle";
export const readRosterCollapsed = (): boolean => { try { return localStorage.getItem("agent-map-roster-collapsed") === "true"; } catch { return false; } };

export function AgentMapRoster({ items, selectedId, onSelect }: {
  items: RosterItem[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const [collapsed, setCollapsed] = useState(readRosterCollapsed);
  const toggleCollapsed = () => { const next = !collapsed; setCollapsed(next); try { localStorage.setItem("agent-map-roster-collapsed", String(next)); } catch { /* Preferences are optional. */ } };
  const [filter, setFilter] = useState<RosterFilter>("all");
  const attentionCount = items.filter(item => item.attention).length;
  const idleCount = items.filter(item => item.idle).length;
  return <aside className={`roster${collapsed ? " collapsed" : ""}`} aria-label="担当（契約）の一覧">
    <div className="r-head"><span className="r-title">担当（契約）</span><button type="button" className="icon-btn" aria-label={collapsed ? "一覧を開く" : "一覧をたたむ"} aria-expanded={!collapsed} onClick={toggleCollapsed}>{collapsed ? "⟩" : "⟨"}</button></div>
    <div className="r-body">
      <div className="r-filter" role="group" aria-label="絞り込み">
        {([["all", "すべて"], ["attention", `要対応 ${attentionCount}`], ["idle", `出番なし ${idleCount}`]] as const).map(([key, label]) => <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>{label}</button>)}
      </div>
      {executorGroups.map(([group, label]) => {
        const visible = items.filter(item => item.group === group && (filter === "all" || (filter === "attention" ? item.attention : item.idle)));
        if (!visible.length) return null;
        return <div key={group}><div className="r-grp">{label}</div>{visible.map(item =>
          <button type="button" key={item.id}
            className={`r-item${selectedId === item.id ? " is-selected" : ""}`}
            aria-label={`${item.label}、${item.state.word}`}
            aria-pressed={selectedId === item.id} onClick={() => onSelect(item.id)}>
            <StatePill state={item.state} bare />
            <ProviderMark id={item.id} label={item.label} className="size-4" /><span className="nm">{item.label}</span>
            <span className="meta"><Gauge percent={item.quota.percent} estimated={item.quota.estimated} /><span>{item.state.key === "ready" ? item.quota.label : item.state.word}</span>{item.badges.map(badge => <BadgeChip key={badge.key} badge={badge} />)}{item.noWork && <span className="badge nowork">PC 作業不可</span>}</span>
          </button>
        )}</div>;
      })}
    </div>
  </aside>;
}
