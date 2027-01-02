"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";
import { useState } from "react";
import Link from "next/link";
import { HelpPopover } from "@/components/ui/help-popover";
import type { ModelRoute } from "@/lib/model-roles-api";
import { agentMapRoutesHref, useOpenRoutes } from "@/components/settings/agent-map/agent-map-links";
import { specialtyMembers, type ExecutorState } from "@/components/settings/agent-map/agent-map-model";
import { StatePill } from "@/components/settings/agent-map/agent-map-status";
import { SPECIALTY_PAID_NOTE, specialtyMemberState } from "@/components/settings/agent-map/inspector-specialty";
import type { SpecialtyData } from "./agent-graph-data";
import { AgentModelPicker } from "./agent-graph-inspector";
import type { ModelChip } from "./agent-graph-canvas";
import {
  addChatRoute, canMoveChatRoute, MAX_CHAT_ROUTES, moveChatRoute, removeChatRoute, replaceChatRoute,
  type ChatRouteList, type ChatRouteSection,
} from "./agent-graph-model";

/** How a route is shown in a row: 「提供元 · モデル」, the strength and the 課金 mark (as the chat model picker names them). */
export type RouteView = ModelChip & { label: string };

const HELP = "会話でモデルを選んでいないとき、通常の上から順に試します。使えない（枠切れ・応答なし・混雑など、送る前に分かる失敗）ときは次へ進み、通常がすべて使えないときは予備の上から順に試します。会話でモデルを選んだときは、その 1 本だけで答えます。Job の工程（計画・作業・レビュー・返し）のモデルはここでは決まりません（経路と実行手段の工程の表が先です）。";
const GROK_BOT_NOTE = "Grok Bot で答えるときは AoiTalk の道具を使えません（仕事の依頼・Docs や Project の読み書き・Job の確認ができず、会話の文だけで答えます）。";
const OPENAI_FREE_NOTE = "OpenAI の無料枠は 1 日の上限を超える前に、送る前で止まり次の行へ進みます。従量課金にはなりません。";
const isGrokBot = (route: ModelRoute) => route.kind === "llm" && route.provider === "grok-bot";
const isOpenAiFree = (route: ModelRoute) => route.kind === "llm" && route.provider === "openai" && route.billing !== "paid";

/**
 * 「会話の経路」 of one Agent: 「この Agent の経路」 (two numbered lists, 通常 and 予備, edited in the draft) or
 * 「全体の決まりに従う」 (the global lists, read only).
 */
export function ChatRoutesSection({ own, inherited, initial, describe, disabled, onChange, onClear }: {
  /** The Agent's own routes in the draft; null while it follows the global rules. */
  own: ChatRouteList | null;
  /** What it uses while it follows the global rules. */
  inherited: ChatRouteList | null;
  /** The starting lists when 「この Agent の経路」 is chosen (what it actually uses now). */
  initial: ChatRouteList | null;
  describe: (route: ModelRoute) => RouteView;
  disabled?: boolean;
  onChange: (list: ChatRouteList) => void;
  onClear: () => void;
}) {
  // 「この Agent の経路」 chosen while there is nothing to start from: the lists are empty until a route is added.
  const [startEmpty, setStartEmpty] = useState(false);
  const [message, setMessage] = useState("");
  const mine = !!own || startEmpty;
  const shown = own ?? (mine ? null : inherited);
  const apply = (next: ChatRouteList | null, refused: string) => { if (next) { setMessage(""); onChange(next); } else setMessage(refused); };
  const choose = (value: "own" | "global") => {
    if (disabled) return;
    if (value === "own" && !own) { if (initial) onChange(initial); else setStartEmpty(true); }
    if (value === "global" && mine) { setStartEmpty(false); setMessage(""); if (own) onClear(); }
  };
  const add = (route: ModelRoute, section: ChatRouteSection) => apply(own ? addChatRoute(own, route, section) : { routes: [route], primaryCount: 1 }, "その経路はもう並びにあります。");
  const routes = shown?.routes ?? [];
  const primaryCount = shown?.primaryCount ?? 0;
  const row = (route: ModelRoute, index: number) => {
    const view = describe(route);
    const name = `${view.label}${view.effort ? ` ${view.effort}` : ""}`;
    return <li key={`${index}:${JSON.stringify(route)}`} className="ag-route-row" data-testid="chat-route-row" data-section={index < primaryCount ? "primary" : "backup"}>
      <span className="ordn">{index + 1}</span>
      {mine && own && route.kind === "llm"
        ? <span className="ag-route-pick"><AgentModelPicker route={route} chip={view} disabled={disabled} row={{ label: view.label, note: `${index + 1} 番目の行だけを差し替えます。保存で新しい版になります。` }} onChange={next => apply(replaceChatRoute(own, index, next), "その経路はもう並びにあります。")} /></span>
        : <span className="grow ag-route-name" title={name}><ProviderMark id={route.kind === "llm" ? route.provider : "pool"} label={view.providerLabel} className="size-4 inline-grid align-middle mr-1" />{view.label}{view.effort && <span className="ag-chip-eff"> {view.effort}</span>}</span>}
      {view.tag && <span className={`ag-tag ${view.tag.tone}`}>{view.tag.label}</span>}
      {isGrokBot(route) && <span className="ag-tag notool" title={GROK_BOT_NOTE}>道具なし</span>}
      {mine && own && <span className="ag-route-btns">
        <button type="button" className="tb-btn icon" aria-label={`${name} を上へ`} disabled={disabled || !canMoveChatRoute(own, index, -1)} onClick={() => apply(moveChatRoute(own, index, -1), "")}>↑</button>
        <button type="button" className="tb-btn icon" aria-label={`${name} を下へ`} disabled={disabled || !canMoveChatRoute(own, index, 1)} onClick={() => apply(moveChatRoute(own, index, 1), "")}>↓</button>
        <button type="button" className="tb-btn icon" aria-label={`${name} を外す`} disabled={disabled || own.routes.length <= 1} title={own.routes.length <= 1 ? "最後の 1 本は外せません（外すときは「全体の決まりに従う」）" : undefined} onClick={() => apply(removeChatRoute(own, index), "")}>✕</button>
      </span>}
    </li>;
  };
  const adder = (section: ChatRouteSection) => mine && <div className="act tight ag-route-add">
    <AgentModelPicker route={null} chip={null} disabled={disabled || routes.length >= MAX_CHAT_ROUTES} onChange={route => add(route, section)}
      add={{ label: section === "primary" ? "＋ 通常に足す…" : "＋ 予備に足す…", note: `選ぶと${section === "primary" ? "通常" : "予備"}の最後に足します（同じ経路は出しません。${MAX_CHAT_ROUTES} 本まで）。保存で新しい版になります。`, exclude: routes }} />
  </div>;
  return <section data-testid="chat-routes" data-model-source={mine ? "agent" : "global"}>
    <h4>会話の経路<HelpPopover label="会話の経路">{HELP}</HelpPopover></h4>
    <div className="seg ag-scope-seg" role="radiogroup" aria-label="会話の経路の出どころ">
      <button type="button" role="radio" aria-checked={mine} disabled={disabled} onClick={() => choose("own")}>この Agent の経路</button>
      <button type="button" role="radio" aria-checked={!mine} disabled={disabled} onClick={() => choose("global")}>全体の決まりに従う</button>
    </div>
    <h4 className="ag-sub-h">通常（上から順に）</h4>
    {routes.length ? <ol className="list ag-routes" aria-label="通常の経路">{routes.slice(0, primaryCount).map((route, i) => row(route, i))}</ol>
      : <p className="hint">{mine ? "まだありません。「＋ 通常に足す…」で選びます。" : "いまの並びは保存のあとに確かめられます。"}</p>}
    {adder("primary")}
    <h4 className="ag-sub-h">予備（通常がすべて使えないとき、上から順に）</h4>
    {routes.length > primaryCount ? <ol className="list ag-routes" aria-label="予備の経路" start={primaryCount + 1}>{routes.slice(primaryCount).map((route, i) => row(route, primaryCount + i))}</ol>
      : <p className="hint">予備はありません。</p>}
    {adder("backup")}
    {message && <p className="hint ag-warn" role="status">{message}</p>}
    {routes.some(isGrokBot) && <p className="why attn">{GROK_BOT_NOTE}</p>}
    {routes.some(isOpenAiFree) && <p className="hint">{OPENAI_FREE_NOTE}</p>}
    {!mine && <p className="hint">変えるには『この Agent の経路』を選ぶか、経路と実行手段の『全体の既定のモデル』で。</p>}
  </section>;
}

// ── 成人向けチームの Agent（チームの経路を読み取り専用で） ──
const SPECIALTY_HELP = "成人向けの表現を含む仕事は、成人向けチームの担当だけで上から順に実行します。使えない担当は飛ばして次へ進みます。成人向けの Agent はこの Agent だけのモデルを選んでも使われないため、ここでは選べません。担当の出し入れは経路と実行手段の台帳（成人向けの列）で、ローカルのモデルと DeepInfra は成人向けチームで変えます。DeepInfra は従量課金で、上の担当がすべて使えないときだけ使い、このチームの外では使いません。";

/** One member of the 成人向けチーム as a row: its name (and model), the 課金 mark and its state. */
export type SpecialtyRouteRow = { id: string; label: string; paid: boolean; state: ExecutorState };
/**
 * The 成人向けチーム's routes in the server's order (specialty members, then DeepInfra when on). The model of a
 * member comes from its ledger row; the local model is the team's own, else the general local model (as the server
 * falls back), else 「自動」.
 */
export function specialtyRouteRows(data: SpecialtyData, modelName: (provider: string, model: string) => string): SpecialtyRouteRow[] {
  const local = data.specialty.local_route ?? data.team.local_route ?? null;
  const ledgerModel = (id: string) => { const row = data.team.model_ledger?.find(entry => entry.executor === id && entry.enabled); return row?.route.kind === "llm" ? row.route.model : null; };
  return specialtyMembers(data.specialty).map(([id, base]) => {
    const model = id === "grok" ? ledgerModel(id) : null;
    return {
      id, paid: id === "deepinfra", state: specialtyMemberState(data.team, data.specialty, id),
      label: model ? `${base}（${model}）` : id === "local_llm" ? `${base}（${local ? modelName(local.provider, local.model) : "自動"}）` : base,
    };
  });
}
/** The whole order for a title: 「1. … → 2. … → 4. DeepInfra · DeepSeek V4 Flash · 従量課金（このチームだけ）」. */
export const specialtyRouteOrder = (rows: SpecialtyRouteRow[]) => rows.map((row, index) => `${index + 1}. ${row.label}${row.paid ? ` · ${SPECIALTY_PAID_NOTE}` : ""}`).join(" → ");

/**
 * 「会話の経路」 of an Agent of the 成人向けチーム: the server always runs the team's routes for it (never the Agent's own),
 * so nothing is chosen here. `rows` null (the team could not be read): the first route, as the map showed before.
 * A saved own model, which is never used, is told and can be removed.
 */
export function SpecialtyRoutesSection({ rows, fallback, ownModel, savedOwn, disabled, onClearOwn }: {
  rows: SpecialtyRouteRow[] | null;
  fallback: RouteView | null;
  /** The draft still holds an own chat model (「この Agent だけの指定」). */
  ownModel: boolean;
  /** The saved version holds one. */
  savedOwn: boolean;
  disabled?: boolean;
  onClearOwn: () => void;
}) {
  const openRoutes = useOpenRoutes();
  return <section data-testid="specialty-routes">
    <h4>会話の経路<HelpPopover label="成人向けチームの経路">{SPECIALTY_HELP}</HelpPopover></h4>
    <h4 className="ag-sub-h">成人向けチームの順番で実行します（この Agent だけの指定はできません）</h4>
    {rows ? rows.length ? <ol className="list ag-routes" aria-label="成人向けチームの経路">{rows.map((row, index) => <li key={row.id} className="ag-route-row" data-testid="specialty-route-row">
      <span className="ordn">{index + 1}</span>
      <span className="grow ag-route-name" title={row.state.why}><ProviderMark id={row.id} label={row.label} className="size-4 inline-grid align-middle mr-1" />{row.label}</span>
      {row.paid && <span className="ag-tag paid">{SPECIALTY_PAID_NOTE}</span>}
      <StatePill state={row.state} />
    </li>)}</ol> : <p className="hint">チームに担当が入っていません。</p>
      : fallback ? <ol className="list ag-routes" aria-label="成人向けチームの経路"><li className="ag-route-row" data-testid="specialty-route-row">
        <span className="ordn">1</span>
        <span className="grow ag-route-name" title={fallback.label}><ProviderMark id={fallback.providerId} label={fallback.providerLabel} className="size-4 inline-grid align-middle mr-1" />{fallback.label}{fallback.effort && <span className="ag-chip-eff"> {fallback.effort}</span>}</span>
        {fallback.tag && <span className={`ag-tag ${fallback.tag.tone}`}>{fallback.tag.label}</span>}
      </li></ol> : <p className="hint">いまの並びは経路と実行手段で確かめられます。</p>}
    {ownModel ? <div className="why attn"><b>保存されている指定は使われていません</b>成人向けの Agent は、この Agent だけの指定があってもチームの順番で実行します。
      <div className="act tight"><button type="button" className="tb-btn" disabled={disabled} onClick={onClearOwn}>使われていない指定を外す</button></div></div>
      : savedOwn ? <p className="hint">保存すると、使われていない「この Agent だけの指定」を外します。</p> : null}
    <div className="act tight"><Link className="linkbtn" href={agentMapRoutesHref("specialty")} onClick={event => { if (!openRoutes) return; event.preventDefault(); openRoutes("specialty"); }}>経路と実行手段で変える →</Link></div>
  </section>;
}
