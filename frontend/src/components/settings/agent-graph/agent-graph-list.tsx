"use client";

import { useState, type CSSProperties } from "react";
import { ProviderMark } from "@/components/chat/chat-model-picker";
import type { AgentBox } from "./agent-graph-canvas";
import type { GraphEdge, MapAssignment, MapGroup } from "./agent-graph-model";
import "./agent-graph-list.css";

const roleNames = { leader: "リーダー", worker: "作業", reviewer: "レビュー", verifier: "検証" } as const;
const rank = { leader: 0, worker: 1, reviewer: 2, verifier: 3 } as const;
const rolesOf = (assignment?: MapAssignment) => [...new Set(assignment?.roles.map(role => role.role) ?? [])].sort((a, b) => rank[a] - rank[b]);
const groupRank: Record<MapGroup["kind"], number> = { entry: 0, direct: 1, user: 2, shared: 3, unassigned: 4, inactive: 5 };

/** Narrow-screen projection of the same Agents and team assignments as the map. */
export function AgentGraphList({ groups, boxes, edges, collapsed, onToggle, onSelect, onSelectTeam, onShowMap }: { groups: MapGroup[]; boxes: Map<string, AgentBox>; edges: GraphEdge[]; collapsed: Set<string>; onToggle: (id: string) => void; onSelect: (id: string) => void; onSelectTeam?: (groupId: string) => void; onShowMap: () => void }) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const outgoing = (id: string) => edges.filter(edge => edge.source === id && edge.kind === "agent").length;
  const badges = (assignment?: MapAssignment) => { const roles = rolesOf(assignment); const labels = [...new Set(assignment?.roles.map(role => role.label).filter((label): label is string => !!label) ?? [])]; return <>{roles.map(role => <span key={role} className={`agl-role agl-${role}`}>{roleNames[role]}</span>)}{labels.map(label => <span key={label} className="agl-role">{label}</span>)}{roles.length > 1 && <span className="agl-role">兼任</span>}</>; };
  const card = (id: string, assignment?: MapAssignment) => {
    const box = boxes.get(id); if (!box) return null; const count = outgoing(id);
    return <button key={id} type="button" className="lv-card" onClick={() => onSelect(id)}>
      <span className="row"><b>{box.name}</b>{badges(assignment)}{box.state !== "active" && <span className="badge idle">{box.stateWord}</span>}{rolesOf(assignment).length ? null : box.scope === "any" || box.scope === "legacy" ? <span className="ag-scope any">誰にでも</span> : box.scope === "lock" ? <span className="ag-scope lock">🔒 誰にでも</span> : count ? <span className="s">→ {count} 件に依頼できる</span> : null}{box.dirty && <span className="ag-dirty" />}</span>
      {box.model ? <span className="ag-chip" title={box.model.title}><ProviderMark id={box.model.providerId} label={box.model.providerLabel} className="size-4 text-[9px]" /><span className="ag-chip-name">{box.model.name}</span>{box.model.effort && <span className="ag-chip-eff">{box.model.effort}</span>}{box.model.tag && <span className={`ag-tag ${box.model.tag.tone}`}>{box.model.tag.label}</span>}{box.more && <span className="ag-chip-more">{box.more.label}</span>}</span> : <span className="s">モデルは全体の表から</span>}
    </button>;
  };
  return <div className="listview ag-list" data-testid="agent-graph-list">
    <p className="hint">幅が狭いので一覧で表示しています。<button type="button" className="linkbtn" onClick={onShowMap}>図で見る</button></p>
    {[...groups].sort((a, b) => groupRank[a.kind] - groupRank[b.kind]).map(group => {
      const byId = new Map(group.assignments.map(a => [a.agentId, a]));
      const members = [...new Set(group.members)].sort((a, b) => (a === group.leaderId ? -1 : b === group.leaderId ? 1 : (rank[rolesOf(byId.get(a))[0]] ?? 4) - (rank[rolesOf(byId.get(b))[0]] ?? 4)));
      const workers = members.filter(id => rolesOf(byId.get(id)).length === 1 && rolesOf(byId.get(id))[0] === "worker");
      const hidden = group.kind === "user" && members.length >= 7 && !expanded.has(group.id) ? new Set(workers.slice(4)) : new Set<string>();
      const visible = members.filter(id => !hidden.has(id));
      const refs = [...new Map(group.references.map(a => [a.agentId, a])).values()];
      const leader = group.kind === "user" ? visible.find(id => id === group.leaderId) : undefined;
      const children = leader ? visible.filter(id => id !== leader) : visible;
      return <section key={group.id} className={`lv-sec agl-section agl-${group.kind}`} style={{ "--agl-color": group.color } as CSSProperties}>
        <h4 className="agl-heading"><button type="button" className="agl-fold" aria-label={`${group.name}を${collapsed.has(group.id) ? "開く" : "折り畳む"}`} aria-expanded={!collapsed.has(group.id)} onClick={() => onToggle(group.id)}>{collapsed.has(group.id) ? "▸" : "▾"}</button>{group.kind === "user" && onSelectTeam ? <button type="button" className="agl-team-name" onClick={() => onSelectTeam(group.id)}>{group.name}</button> : <span>{group.name}</span>} <span>· {group.kind === "user" ? new Set([...members, ...refs.map(a => a.agentId)]).size : members.length}</span></h4>
        {!collapsed.has(group.id) && <>
          {group.kind === "user" && !group.leaderId && <p className="agl-empty">リーダー未選任</p>}
          {leader && card(leader, byId.get(leader))}
          <div className={group.kind === "user" || group.kind === "direct" ? "agl-children" : undefined}>
            {children.map(id => <div key={id}>{card(id, byId.get(id))}{group.kind === "shared" && byId.get(id) && <p className="agl-uses">{new Set(byId.get(id)!.teamIds).size} チームで使用</p>}</div>)}
            {members.length > visible.length && <button type="button" className="linkbtn agl-more" onClick={() => setExpanded(previous => new Set(previous).add(group.id))}>ほか {members.length - visible.length} 件を全部見る</button>}
            {refs.map(ref => { const box = boxes.get(ref.agentId); return box && <button key={ref.agentId} type="button" className="agl-reference" onClick={() => onSelect(ref.agentId)}>{badges(ref)}<span>{box.name}</span><span>（共有）↗</span></button>; })}
          </div>
        </>}
      </section>;
    })}
  </div>;
}
