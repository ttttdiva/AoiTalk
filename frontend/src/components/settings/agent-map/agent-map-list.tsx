"use client";

import type { AgentMapSelection, MapEntries, MapSpecialty } from "./agent-map-canvas";
import type { MapLane } from "./agent-map-layout";
import { tiers } from "./agent-map-model";
import type { RosterItem } from "./agent-map-roster";
import { BadgeChip, Gauge, StateIcon, StatePill } from "./agent-map-status";

export function AgentMapList({ lanes, items, entries, specialty, fallbackRoles, individualCount, compare, tierLabel, narrow, onSelect, onShowMap }: {
  lanes: MapLane[]; items: RosterItem[]; entries: MapEntries; specialty: MapSpecialty; fallbackRoles: string; individualCount: number | null;
  compare: boolean; tierLabel: string; narrow: boolean;
  onSelect: (selection: AgentMapSelection) => void; onShowMap: () => void;
}) {
  const attention = items.filter(item => item.attention);
  return <div className="listview" aria-label="エージェント編成の一覧">
    {narrow && <div className="lv-top"><button type="button" className="tb-btn" onClick={onShowMap}>図を縮小して見る</button></div>}
    {attention.length > 0 && <section className="lv-sec"><h4>要対応 {attention.length}</h4>
      {attention.map(item => {
        const reason = item.state.key === "ready" ? item.badges.find(b => b.tone === "fail")?.why ?? item.state.why : item.state.why;
        return <button type="button" className="lv-card" key={item.id} onClick={() => onSelect({ type: "executor", id: item.id })}>
          <span className="row"><b>{item.label}</b><StatePill state={item.state} />{item.badges.map(b => <BadgeChip key={b.key} badge={b} />)}</span>
          {reason && <span className="hint">{reason}</span>}
        </button>;
      })}
    </section>}
    <section className="lv-sec"><h4>入口</h4>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "entry", id: "chat" })}><span className="row"><b>全体の既定のモデル</b><StatePill state={entries.chat.state} /><span className="s">{entries.chat.model}</span></span></button>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "entry", id: "task" })}><span className="row"><b>Task の自動着手</b><StatePill state={entries.task.enabled ? { key: "ready", tone: "ready", word: "オン" } : { key: "off", tone: "neutral", word: "オフ" }} /><span className="s">{entries.task.detail}</span></span></button>
    </section>
    <section className="lv-sec"><h4>工程（{compare ? "3段" : tierLabel}）</h4>
      {lanes.map(lane => {
        const warn = lane.cells.some(cell => cell.warning);
        return <div className="lv-card lane" key={lane.role}>
          <button type="button" className="row lv-head" onClick={() => onSelect({ type: "lane", role: lane.role })}><b>{lane.label}</b><span className="badge kind">{lane.uses}</span>{warn && <span className="st attn"><StateIcon state="signin" /><span>候補なし</span></span>}</button>
          {lane.cells.map(cell => <div className="lv-chips" key={cell.tier}>
            {compare && <span className="chip bare">{tiers[cell.tier]}</span>}
            {cell.routes.length ? cell.routes.map((route, i) => <button type="button" key={i} className={`chip${route.reserve ? " grp" : ""}${route.noWork ? " nowork" : ""}${route.paid ? " paid" : ""}`} aria-label={`${lane.label}・${tiers[cell.tier]}の ${i + 1} 番目、${route.label}、${route.model}、${route.state.word}${route.reserve ? "、予備の段" : ""}${route.noWork ? "、PC 作業不可のため使われない" : ""}`} onClick={() => onSelect({ type: "route", role: lane.role, tier: cell.tier, index: i })}>
              <span className="o">{i + 1}</span><StatePill state={route.state} bare />{route.label} <span className="o">{route.model}{route.reserve ? " · 予備" : ""}{route.noWork ? " · PC 作業不可" : ""}</span>
            </button>) : <span className="chip err">候補なし</span>}
          </div>)}
        </div>;
      })}
    </section>
    <section className="lv-sec"><h4>成人向け（NSFW）チーム</h4>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "specialty" })}>
        <span className="lv-chips">{specialty.members.filter(m => m.inTeam).map((member, i) => <span className="chip" key={member.id}><span className="o">{i + 1}</span><StatePill state={member.state} bare />{member.label}</span>)}</span>
        <span className="hint">DeepInfra（従量課金）を最後の予備に{specialty.paidFallback ? "使う" : "使わない"}{specialty.usable ? "" : " · ▲ 使える担当がありません"}</span>
      </button>
    </section>
    <section className="lv-sec"><h4>担当（契約）</h4>
      {items.map(item => <button type="button" className="lv-card" key={item.id} onClick={() => onSelect({ type: "executor", id: item.id })}>
        <span className="row"><b>{item.label}</b><StatePill state={item.state} /><Gauge percent={item.quota.percent} estimated={item.quota.estimated} /><span className="s">{item.quota.label}</span>{item.badges.map(b => <BadgeChip key={b.key} badge={b} />)}{item.noWork && <span className="badge nowork">PC 作業不可</span>}</span>
      </button>)}
    </section>
    <section className="lv-sec"><h4>候補が尽きたとき</h4>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "fallback", id: "agents" })}><b>担当ごとの経路{individualCount != null ? `（${individualCount}）` : ""}</b></button>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "fallback", id: "roles" })}><b>用途別の予備</b> <span className="s">{fallbackRoles}</span></button>
      <button type="button" className="lv-card" onClick={() => onSelect({ type: "fallback", id: "pool" })}><b>予備の段（自動）</b></button>
    </section>
  </div>;
}
