"use client";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { pickerGroups } from "@/lib/model-picker";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { HelpPopover } from "@/components/ui/help-popover";
import { useEffect, useState } from "react";
import { pooled } from "@/lib/async-pool";
import { agentApi, type AgentModelOverrides, type AgentRecord } from "@/lib/agents-api";
import { withBasePath } from "@/lib/base-path";
import { GLOBAL_ROUTE_ROLES, WORK_ROLE_LABELS, routeLabel, type ModelRoles, type ModelRoute } from "@/lib/model-roles-api";
import { agentMapAgentHref, useOpenAgent, useOpenSettings } from "./agent-map-links";
import { routeFallbackEndLabel } from "@/lib/route-fallback";
import type { Catalog } from "./agent-map-model";
import type { ProviderBilling } from "@/lib/model-role-billing";
import { agentDisambiguation, readableAgentName } from "@/lib/agent-display";
import { PaidChoicesHint } from "./inspector-entry";
import { choicePickerModel, hiddenPaid, modelChoices, routeKey } from "./inspector-model-choices";

export type IndividualRoute = { agent: AgentRecord; overrides: AgentModelOverrides; routes: ModelRoute[] };
/** The default chat Agent (窓口) and whether its current version has its own chat routes. */
export type EntryAgent = { id: string; name: string; own: boolean };
type IndividualRoutes = { rows: IndividualRoute[]; entry: EntryAgent | null };
let individualRoutesPromise: Promise<IndividualRoutes> | null = null;
function loadIndividualRoutes(refresh = false): Promise<IndividualRoutes> {
  if (refresh || !individualRoutesPromise) {
    const request = (async () => {
      const list = await agentApi.list();
      const all = await pooled(list.agents.filter(agent => agent.state !== "retired").map(agent => async () => {
        const revision = (await agentApi.revisions(agent.id, 1)).revisions[0];
        const overrides = (revision?.model_overrides ?? {}) as AgentModelOverrides;
        const routes = Object.values(overrides).flatMap(value => typeof value === "object" && value !== null && "routes" in value ? value.routes : []);
        return { agent, overrides, routes };
      }));
      const entry = all.find(row => row.agent.is_default_chat_agent);
      return {
        rows: all.filter(row => row.overrides.difficulty_routing === false || row.routes.length > 0),
        entry: entry ? { id: entry.agent.id, name: readableAgentName(entry.agent.display_name), own: !!entry.overrides.chat?.routes?.length } : null,
      };
    })();
    individualRoutesPromise = request;
    void request.catch(() => { if (individualRoutesPromise === request) individualRoutesPromise = null; });
  }
  return individualRoutesPromise;
}
/** Agents whose current revision carries its own routes (or opts out of the difficulty table). */
export function useIndividualRoutes(active: boolean) {
  const [rows, setRows] = useState<IndividualRoute[] | null>(null);
  const [entry, setEntry] = useState<EntryAgent | null>(null);
  const [error, setError] = useState("");
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    if (!active) return;
    let alive = true;
    void loadIndividualRoutes().then(value => { if (alive) { setRows(value.rows); setEntry(value.entry); setError(""); } }).catch(() => { if (alive) setError("担当ごとの経路を読み込めませんでした。"); });
    return () => { alive = false; };
  }, [active, generation]);
  const refresh = () => { void loadIndividualRoutes(true).catch(() => {}); setGeneration(value => value + 1); };
  return { rows, entry, error, refresh };
}

export function InspectorFallback({ kind, catalog, roles, pools = [], billing = {}, individual, onRolesChange, onOpenExecutor }: { kind: "agents" | "roles" | "pool"; catalog: Catalog | null; roles: ModelRoles["roles"]; pools?: string[]; billing?: ProviderBilling; individual: { rows: IndividualRoute[] | null; error: string }; onRolesChange: (value: ModelRoles["roles"]) => void; onOpenExecutor?: (id: string) => void }) {
  const openSettings = useOpenSettings();
  const openAgent = useOpenAgent();
  const billingContext = useFreeTeamBillingContext();
  const agentNames = agentDisambiguation((individual.rows ?? []).map(row => row.agent));
  if (kind === "agents") return <>
    <h3>担当ごとの経路 <HelpPopover label="担当ごとの経路"><p>会話では、この並びを上から順に使います。Job の工程では、工程の表の候補のあとに使います（Agent の編集で『難易度別の経路を使う』を外すと、この並びが先になります）。</p></HelpPopover></h3>
    {individual.error && <p role="alert" className="why fail">{individual.error}</p>}
    <section>
      <h4>個別の経路を持つ担当 {individual.error && !individual.rows ? "" : individual.rows?.length ?? "…"}</h4>
      <ul className="list">{individual.rows?.map(({ agent, overrides }) => {
        const summary = chatRouteSummary(overrides, catalog);
        return <li key={agent.id} className="am-individual">
          <span className="grow am-individual-name">
            <span className="am-individual-title">{agentNames.get(agent.id) ?? readableAgentName(agent.display_name)}</span>
            {summary && <span className="s" title={summary}>{summary}</span>}
          </span>
          {overrides.difficulty_routing === false && <span className="badge kind">編成から外れています</span>}
          <a className="linkbtn" href={withBasePath(agentMapAgentHref(agent.id))} onClick={event => { if (openAgent) { event.preventDefault(); openAgent(agent.id); } }}>開く →</a>
          <a className="linkbtn" href={withBasePath(`/operations?tab=agents&agent=${encodeURIComponent(agent.id)}&panel=role`)}>役割ごと →</a>
        </li>;
      })}</ul>
    </section>
  </>;
  if (kind === "pool") return <>
    <h3>無料枠プール（自動）</h3>
    <p className="sub">どの経路にも無料枠プールが無いとき、工程に応じた pool（計画=重い、レビュー=取りまとめ 等）を最後に自動で足します。設定はありません。</p>
    <p className="hint">プールの資格情報と候補は <button type="button" className="linkbtn" onClick={() => openSettings("free-team")}>言語モデル › Free Team 設定</button>。</p>
  </>;
  const options = modelChoices(catalog, pools, billing, billingContext);
  const toGroups = (list: typeof options, current?: ModelRoute) => [
    ...(current && !options.some(option => routeKey(option.route) === routeKey(current)) ? [{ label: "現在の設定", options: [{ value: routeKey(current), label: label(current) }] }] : []),
    ...pickerGroups(list.map(option => choicePickerModel(option))),
  ];
  const replaceGroups = (route: ModelRoute) => toGroups(options, route);
  const addGroups = (routes: ModelRoute[]) => toGroups(options.filter(option => !routes.some(route => routeKey(route) === routeKey(option.route))));
  const label = (route: ModelRoute) => options.find(option => routeKey(option.route) === routeKey(route))?.label ?? routeLabel(route);
  return <>
    <h3>用途別の予備 <HelpPopover label="用途別の予備"><p>工程の候補と担当の経路が尽きたときに、この順に使うモデルです。空なら会話と同じモデルを使います。ここが正本です（言語モデルの節は表示だけ）。会話タイトルは、会話の題名を作るモデルです。</p><p>OpenAI と OpenRouter は「（無料枠）」と「（従量課金）」を別の候補として選びます。</p></HelpPopover></h3>
    <PaidChoicesHint providers={hiddenPaid(catalog, billing)} onOpen={onOpenExecutor} />
    {GLOBAL_ROUTE_ROLES.map(role => {
      const routes = roles[role]?.routes ?? [];
      const update = (next: ModelRoute[]) => onRolesChange({ ...roles, [role]: { ...roles[role], routes: next } });
      const move = (from: number, to: number) => { const next = [...routes]; const [item] = next.splice(from, 1); next.splice(to, 0, item); update(next); };
      const name = WORK_ROLE_LABELS[role];
      return <section key={role} aria-label={`${name}の予備`}>
        <h4>{name}</h4>
        {routes.length ? <ul className="list">{routes.map((route, index) => <li key={`${routeKey(route)}-${index}`}>
          <span className="ordn">{index + 1}</span>
          <SearchableSelect className="am-select grow" aria-label={`${name}の予備 ${index + 1}`} value={routeKey(route)} groups={replaceGroups(route)} onValueChange={value => { const picked = options.find(option => routeKey(option.route) === value)?.route; if (picked) update(routes.map((item, i) => i === index ? picked : item)); }} />
          <button type="button" className="tb-btn icon" aria-label={`${label(route)} を上へ`} disabled={index === 0} onClick={() => move(index, index - 1)}>↑</button>
          <button type="button" className="tb-btn icon" aria-label={`${label(route)} を下へ`} disabled={index === routes.length - 1} onClick={() => move(index, index + 1)}>↓</button>
          <button type="button" className="tb-btn icon" aria-label={`${label(route)} を外す`} onClick={() => update(routes.filter((_, i) => i !== index))}>✕</button>
        </li>)}</ul> : <p className="hint">{role === "title" ? "その会話で答えたモデルで作ります。" : "会話と同じモデルを使います。"}</p>}
        <div className="act">
          <SearchableSelect className="am-select wide" aria-label={`${name}の予備を追加`} value="" placeholder="＋ 予備を追加…" groups={addGroups(routes)} onValueChange={value => { const picked = options.find(option => routeKey(option.route) === value)?.route; if (picked) update([...routes, picked]); }} />
          {routes.length > 0 && <button type="button" className="tb-btn" onClick={() => update([])}>会話と同じに</button>}
        </div>
      </section>;
    })}
  </>;
}

/** 「通常 N 本・予備 M 本（先頭 提供元 · モデル）」 of an Agent's own chat routes; empty when it has none. */
export function chatRouteSummary(overrides: AgentModelOverrides, catalog: Catalog | null): string {
  const routes = overrides.chat?.routes ?? [];
  if (!routes.length) return "";
  const count = overrides.chat?.primary_count;
  const primary = Math.max(1, Math.min(routes.length, typeof count === "number" && Number.isInteger(count) ? count : 1));
  const first = routes[0];
  const name = first.kind === "pool" ? `Free Team の共有枠 · ${first.pool_id}` : routeFallbackEndLabel({ provider: first.provider, model: first.model }, catalog?.providers);
  return `通常 ${primary} 本・予備 ${routes.length - primary} 本（先頭 ${name}）`;
}

/** One-line summary for the fallback card: 「会話と同じ」 or the first route of each role. */
export function fallbackRolesSummary(roles: ModelRoles["roles"] | undefined): string {
  const parts = GLOBAL_ROUTE_ROLES.map(role => ({ role, count: roles?.[role]?.routes?.length ?? 0 }));
  if (parts.every(part => !part.count)) return "コード・レビュー・調査・要約：会話と同じ";
  return parts.filter(part => part.role !== "title" || part.count).map(part => `${WORK_ROLE_LABELS[part.role]} ${part.count ? `${part.count} 件` : "会話と同じ"}`).join("・");
}
