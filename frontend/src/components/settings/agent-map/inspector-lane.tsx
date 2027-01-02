"use client";

import { HelpPopover } from "@/components/ui/help-popover";
import { StatePill } from "./agent-map-status";
import { PICK_ORDER_TEXT, roleTitles, tiers, type Role, type Tier } from "./agent-map-model";
import type { MapCell } from "./agent-map-layout";

/** A stage: per difficulty, the uses it picks from and the order the server would try now (read-only). */
export function LaneInspector({ role, cells, onSelectRoute, onOpenLedger }: { role: Role; cells: MapCell[]; onSelectRoute: (tier: Tier, index: number) => void; onOpenLedger: () => void }) {
  return <>
    <h3>{roleTitles[role]} <HelpPopover label={roleTitles[role]}><p>{PICK_ORDER_TEXT}枠切れの担当は除外し、同時数の上限まで動いている担当は空いている担当に譲ります。</p></HelpPopover></h3>
    {cells.map(cell => <section key={cell.tier}>
      <h4>{tiers[cell.tier]} <span className="badge kind">{cell.uses}</span></h4>
      {cell.routes.length ? <ul className="list">{cell.routes.map((route, i) => <li key={i}>
        <span className="ordn">{i + 1}</span>
        <button type="button" className="linkbtn grow" onClick={() => onSelectRoute(cell.tier, i)}>{route.label} · {route.model}</button>
        {route.reserve && <span className="badge info">予備</span>}
        <StatePill state={route.state} bare />
      </li>)}</ul> : <p className="hint">{cell.emptyText}。</p>}
      {cell.warning && cell.routes.length > 0 && <div className="why attn"><b>動ける候補がありません</b>入っている担当がすべて使えない状態です。</div>}
    </section>)}
    <div className="act"><button type="button" className="tb-btn" onClick={onOpenLedger}>台帳を開く</button></div>
  </>;
}
