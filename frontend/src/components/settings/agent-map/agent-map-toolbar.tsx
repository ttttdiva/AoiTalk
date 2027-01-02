"use client";

import { HelpPopover } from "@/components/ui/help-popover";
import type { Tier } from "./agent-map-model";

export type AgentMapTierChoice = Tier | "compare";
export type AgentMapViewMode = "map" | "list" | "ledger";
export function AgentMapHelp() {
  return <>
    <p>図の行が工程、行の中が試す順です。左の候補が使えないときに右へ進みます。囲みの「予備の段」は、動くことを優先して最後に試す候補です。</p>
    <p>有効なモデルを、役割と作業内容に応じて選びます。簡単な作業を担当する場合だけ無料枠を優先します。</p>
  </>;
}

export function AgentMapToolbar({ view, onViewChange, tier, warnings, checking, dirtyCount, savedMessage, canUndo, preparing, expanded, onTierChange, onRefresh, onUndo, onDiscard, onSave, onExpand }: {
  view: AgentMapViewMode;
  onViewChange: (view: AgentMapViewMode) => void;
  tier: AgentMapTierChoice;
  warnings: Record<Tier, number>;
  checking: boolean;
  dirtyCount: number;
  savedMessage?: string;
  canUndo: boolean;
  /** The save button waits for the preview before it shows the confirmation. */
  preparing: boolean;
  expanded: boolean;
  onTierChange: (tier: AgentMapTierChoice) => void;
  onRefresh: () => void;
  onUndo: () => void;
  /** Drops all unsaved changes after a confirmation; shown only while there are some. */
  onDiscard?: () => void;
  onSave: () => void;
  onExpand: () => void;
}) {
  return <div className="am-toolbar" role="toolbar" aria-label="エージェント編成の操作">
    <div className="seg" role="group" aria-label="難易度">
      {([["light", "軽い", "軽"], ["standard", "標準", "標"], ["hard", "難しい", "難"], ["compare", "3段で比べる", "3段"]] as const).map(([key, label, short]) => <button type="button" key={key} aria-pressed={tier === key} aria-label={key !== "compare" && warnings[key] > 0 ? `${label}（警告 ${warnings[key]}）` : label} onClick={() => onTierChange(key)}>
        <span className="tb-label">{label}</span><span className="tb-short" aria-hidden="true">{short}</span>
        {key !== "compare" && warnings[key] > 0 && <span className="cnt" aria-hidden="true">▲{warnings[key]}</span>}
      </button>)}
    </div>
    <div className="seg" role="group" aria-label="表示">
      <button type="button" aria-pressed={view === "map"} onClick={() => onViewChange("map")}>図</button>
      <button type="button" aria-pressed={view === "list"} onClick={() => onViewChange("list")}>一覧</button>
      <button type="button" aria-pressed={view === "ledger"} onClick={() => onViewChange("ledger")}>台帳</button>
    </div>
    <button type="button" className="tb-btn" disabled={checking} aria-label={checking ? "確認中" : "再確認"} title="実行手段の状態を確かめ直します" onClick={onRefresh}>⟳ <span className="tb-label">{checking ? "確認中…" : "再確認"}</span></button>
    <span className="tb-sp" />
    {dirtyCount > 0 ? <span className="dirty-pill" role="status">未保存の変更 {dirtyCount}</span> : savedMessage ? <span className="saved-msg" role="status">{savedMessage}</span> : null}
    <button type="button" className="tb-btn" disabled={!canUndo} aria-label="元に戻す" title="1つ前に戻す (Ctrl+Z)" onClick={onUndo}>↶ <span className="tb-label">元に戻す</span></button>
    {dirtyCount > 0 && onDiscard && <button type="button" className="tb-btn" title="未保存の変更をすべて捨てて、保存済みの編成に戻します" onClick={onDiscard}>変更を破棄</button>}
    <button type="button" className="tb-btn primary" disabled={!dirtyCount} aria-busy={preparing} onClick={onSave}>{preparing ? "見込みを計算中…" : "保存"}</button>
    <button type="button" className="tb-btn" aria-pressed={expanded} aria-label={expanded ? "元の大きさに戻す" : "画面いっぱいに広げる"} title={expanded ? "元の大きさに戻す (Esc)" : "画面いっぱいに広げる"} onClick={onExpand}>⤢</button>
    <span className="am-help"><HelpPopover label="エージェント編成"><AgentMapHelp /></HelpPopover></span>
  </div>;
}
