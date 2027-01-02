"use client";

import Link from "next/link";

import { useState } from "react";
import { pyFetch } from "../llm-model-section-types";
import { providerLabel } from "@/lib/provider-labels";
import { AppSelect } from "@/components/ui/app-select";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { HelpPopover } from "@/components/ui/help-popover";
import { GptDotsStatus } from "../gpt-dots-status";
import { MuseSignIn } from "./muse-sign-in";
import { PanelHeading } from "./agent-map-inspector";
import { ModelBenchmarkHistory } from "./model-benchmark-history";
import { useOpenSettings } from "./agent-map-links";
import { hasRouteBilling } from "@/lib/model-role-billing";
import { roundWeeklyHours, costTierLabels, executorKind, formatMinute, lastFailureText, LOCAL_PROVIDERS, type Catalog, type ExecutorBadge, type ExecutorState, type Provider, type Team, type WorkspaceWork } from "./agent-map-model";
import type { RouteLedgerRow } from "./inspector-route";

export type ExecutorRoute = { role: string; tier: string; index: number; label: string; model: string };
export type ExecutorInspectorProps = {
  provider: Provider;
  label: string;
  state: ExecutorState;
  badges: ExecutorBadge[];
  team: Team;
  catalog: Catalog | null;
  routes: ExecutorRoute[];
  /** Saved and drafted paid routes of this provider (工程・予備), to warn before 「無料枠だけ」 stops them. */
  paidRoutes?: number;
  /** PC 作業（作業：コードに入れるか）. Only the executors the server lets the owner switch. */
  workspaceWork?: WorkspaceWork;
  onWorkspaceWorkChange?: (enabled: boolean) => void;
  specialtyMember: boolean;
  /** This executor's rows of the ledger, as the draft has them. */
  ledgerRows?: RouteLedgerRow[];
  onOpenLedger?: (id?: string) => void;
  checking: boolean;
  onChange: (change: Partial<Team>) => void;
  onRecheck: () => void;
  onMuseFinished: () => void;
  onSelectRoute: (route: ExecutorRoute) => void;
};

const weekdays = ["月", "火", "水", "木", "金", "土", "日"];

/** 「失敗の罰を解除」: clears this executor's route-health penalty through the manual reset API (design §5). */
function RouteHealthReset({ executor, label }: { executor: string; label: string }) {
  const [state, setState] = useState<"idle" | "working" | "done" | "failed">("idle");
  const reset = async () => {
    setState("working");
    try {
      await pyFetch("/settings/route-health/reset", { method: "POST", body: JSON.stringify({ targets: [executor] }) });
      setState("done");
    } catch {
      setState("failed");
    }
  };
  return <section>
    <h4>失敗の罰</h4>
    <p className="hint">続けて失敗した担当は、しばらくの間うしろに回されます。設定を直したあとは、過去の失敗による罰を今すぐ解除できます（失敗の記録そのものは残ります）。</p>
    <div className="act"><button type="button" className="tb-btn" disabled={state === "working"} onClick={() => void reset()}>{state === "working" ? "解除中…" : "失敗の罰を解除"}</button>
      {state === "done" && <span className="hint">{label} の罰を解除しました。</span>}
      {state === "failed" && <span className="hint">解除できませんでした。時間をおいてもう一度試してください。</span>}</div>
  </section>;
}
const badgeBox: Record<ExecutorBadge["tone"], string> = { fail: "fail", info: "ready", idle: "neutral" };

/** Local models offered for the local executor, grouped by runtime. */
export function localModelGroups(catalog: Catalog | null) {
  return (catalog?.providers ?? []).filter(group => LOCAL_PROVIDERS.includes(group.id)).flatMap(group => [
    { id: group.id, label: providerLabel(group.id, [group]), models: group.models.filter(model => model.runtime !== "strata") },
    { id: group.id, label: "Strata", models: group.models.filter(model => model.runtime === "strata") },
  ]).filter(group => group.models.length);
}

export function ExecutorInspector({ provider: p, label, state, badges, team, catalog, routes, paidRoutes = 0, workspaceWork, onWorkspaceWorkChange, specialtyMember, ledgerRows = [], onOpenLedger, checking, onChange, onRecheck, onMuseFinished, onSelectRoute }: ExecutorInspectorProps) {
  const quota = p.quota;
  const windowConfig = team.quota_windows?.[p.id];
  const locked = quota?.source === "measured" && !quota.probe;
  const timezone = windowConfig?.timezone ?? "Asia/Tokyo";
  const updateWindow = (update: Partial<NonNullable<Team["quota_windows"]>[string]>) => onChange({ quota_windows: { ...team.quota_windows, [p.id]: { reset_weekday: 0, reset_time: "00:00", timezone: "Asia/Tokyo", weekly_budget_hours: null, ...windowConfig, ...update } } });
  const localValue = team.local_route ? `${team.local_route.provider}/${team.local_route.model}` : "";
  const groups = localModelGroups(catalog);
  const localExists = groups.some(group => group.models.some(model => `${group.id}/${model.id}` === localValue));
  const lastFailure = lastFailureText(p);
  const openSettings = useOpenSettings();
  const percent = quota?.used_ratio != null ? Math.round(quota.used_ratio * 100) : null;
  return <>
    <h3>{label}</h3>
    <p className="sub">{executorKind(p)}{p.detail ? ` · ${p.detail}` : ""}</p>
    {state.key !== "ready" && <div className={`why ${state.tone}`}><b>{state.word}</b>{state.why}{state.fix && <><br /><span className="fix">直し方: {state.fix}</span></>}</div>}
    {/* The 課金 section below counts the paid routes itself; one message is enough. */}
    {badges.filter(badge => !(badge.key === "billing" && hasRouteBilling(p.id) && paidRoutes > 0 && (team.provider_billing[p.id] ?? "free") !== "paid")).map(badge => <div key={badge.key} className={`why ${badgeBox[badge.tone]}`}><b>{badge.word}</b>{badge.why}{badge.key === "billing" ? <><br />直し方: 下の「課金」を「従量課金も可」にします。</> : null}</div>)}
    {workspaceWork && !workspaceWork.enabled && <div className="why neutral"><b>PC 作業不可</b>ファイルを触る工程（作業：コード）では使いません。文章の仕事とレビューには入ります。</div>}
    <div className="act">
      {p.id === "muse" && <MuseSignIn onFinished={onMuseFinished} />}
      {p.id === "gpt_dots" && <GptDotsStatus compact />}
      <button type="button" className="tb-btn" disabled={checking} onClick={onRecheck}>{checking ? "確認中…" : "再確認"}</button>
    </div>
    {(p.id === "muse" || p.id === "gpt_dots") && <Link href={`/operations?tab=resources&resource_kind=${p.id === "muse" ? "muse_vm" : "gpt_dots_vm"}`} className="text-primary underline">いまの占有を見る →</Link>}
    {workspaceWork && <section>
      <div className="fld">
        <span className="lbl-help">PC 作業<HelpPopover label="PC 作業">
          <p>「作業可能」の担当だけが、ファイルを触る工程（作業：コード）の候補に入ります。「作業不可」にすると、工程の候補でも予備の段でもその工程では飛ばします。文章の仕事とレビューには影響しません。</p>
          {(p.id === "muse" || p.id === "gpt_dots") && <p>{label} は、自分の側の Home MCP Gateway 経由でこの PC を操作して作業します。</p>}
          <p>既定は「{workspaceWork.default ? "作業可能" : "作業不可"}」です。</p>
        </HelpPopover></span>
        <span className="seg work" role="group" aria-label={`${label}の PC 作業`}>
          <button type="button" className="yes" aria-pressed={workspaceWork.enabled} onClick={() => { if (!workspaceWork.enabled) onWorkspaceWorkChange?.(true); }}>作業可能</button>
          <button type="button" className="no" aria-pressed={!workspaceWork.enabled} onClick={() => { if (workspaceWork.enabled) onWorkspaceWorkChange?.(false); }}>作業不可</button>
        </span>
      </div>
    </section>}
    {p.api && <section>
      <PanelHeading label="課金" help={hasRouteBilling(p.id)
        ? <><p>{label} で従量課金の経路を使ってよいかの許可です。モデルを選ぶ場所では、同じモデルが「（無料枠）」と「（従量課金）」の 2 つに分かれます。</p><p>「無料枠だけ」の間は「（従量課金）」を選べず、保存済みの従量課金の経路も実行時に飛ばします。「（無料枠）」の経路はどちらでも使えます（{p.id === "openrouter" ? "OpenRouter は :free のモデルだけ" : "無料枠が尽きたら次の候補へ"}）。</p></>
        : <p>{label} を従量課金で使ってよいかの許可です。この API には無料の経路が無いため、「無料枠だけ」の間は工程に入れても実行時に飛ばします。</p>}>課金</PanelHeading>
      <div className="fld"><span>使ってよい範囲</span><AppSelect className="am-select" aria-label={`${label}の課金`} value={team.provider_billing[p.id] ?? "free"} onValueChange={value => onChange({ provider_billing: { ...team.provider_billing, [p.id]: value as "free" | "paid" } })}><option value="free">無料枠だけ</option><option value="paid">従量課金も可</option></AppSelect></div>
      {hasRouteBilling(p.id) && <p className="hint">{(team.provider_billing[p.id] ?? "free") === "paid" ? "モデルの選択肢に「（従量課金）」も出ます。既定は「（無料枠）」です。" : "モデルの選択肢は「（無料枠）」だけです。"}</p>}
      {hasRouteBilling(p.id) && (team.provider_billing[p.id] ?? "free") !== "paid" && paidRoutes > 0 && <p className="why neutral"><b>従量課金の経路 {paidRoutes} 件</b>保存すると、この指定を外して「（無料枠）」の経路に戻します。</p>}
    </section>}
    {p.id === "local_llm" && <section>
      <h4>使うモデル</h4>
      <div className="fld"><span>工程で使うモデル</span><SearchableSelect className="am-select" aria-label="ローカル LLM で使うモデル" value={localValue} onValueChange={value => { const [provider, ...model] = value.split("/"); onChange({ local_route: value ? { provider, model: model.join("/") } : null }); }} groups={[{ label: "自動", options: [{ value: "", label: "自動（会話の設定と同じ）" }] }, ...(localValue && !localExists ? [{ label: "現在の設定", options: [{ value: localValue, label: team.local_route?.model ?? localValue }] }] : []), ...groups.map(group => ({ label: `${group.label} · ローカル`, options: group.models.map(model => ({ value: `${group.id}/${model.id}`, label: model.label || model.id })) }))]} /></div>
      <p className="hint">接続先とモデルの用意は <button type="button" className="linkbtn" onClick={() => openSettings("llm-model")}>言語モデル › 接続・ローカル</button> で行います。</p>
    </section>}
    <section>
      <h4>利用枠</h4>
      {percent != null ? <>
        <div className={`bigbar${percent >= 100 ? " full" : ""}${quota?.source === "estimated" ? " est" : ""}`} role="img" aria-label={`今週 残 ${Math.max(0, 100 - percent)}%（${quota?.source === "measured" ? "実測" : "見積り"}）`}><i style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} /></div>
        <dl className="kv">
          <dt>今週</dt><dd>残 {Math.max(0, 100 - percent)}%（{quota?.source === "measured" ? "実測" : "見積り"}）</dd>
          <dt>次のリセット</dt><dd>{formatMinute(quota?.resets_at, { weekday: true, timezone }) || "不明"}</dd>
          {state.key === "exhausted" && <><dt>残高切れ</dt><dd>{quota?.probe ? `復帰を確認中（${quota.detail?.match(/（(.+?) に確認）/)?.[1] ?? "約30分ごと"} に確認）` : `${formatMinute(quota?.exhausted_until, { timezone })} まで使いません`}</dd></>}
          {quota?.reserved && <><dt>取り置き</dt><dd>一般の仕事では後ろに回しています</dd></>}
          {quota?.effective_weekly_hours != null && <><dt>実績による補正</dt><dd>約 {roundWeeklyHours(quota.effective_weekly_hours)} 時間で残高切れ（目安 {windowConfig?.weekly_budget_hours ?? "–"} 時間）</dd></>}
        </dl>
      </> : <p className="hint">使用量は不明です。</p>}
      <p className="hint"><button type="button" className="linkbtn" onClick={() => openSettings("provider-usage-limits")}>AI利用枠で詳しく見る →</button></p>
    </section>
    <RouteHealthReset executor={p.id} label={label} />
    <details className="more">
      <summary>細かい設定</summary>
      <section>
        <h4>リセット {locked && <span className="badge kind">実測値を使用中</span>}</h4>
        <div className="fld"><span>曜日</span><AppSelect className="am-select" aria-label={`${label}のリセット曜日`} disabled={locked} value={String(windowConfig?.reset_weekday ?? 0)} onValueChange={value => updateWindow({ reset_weekday: Number(value) })}>{weekdays.map((day, i) => <option key={day} value={String(i)}>{day}曜日</option>)}</AppSelect></div>
        <label className="fld"><span>時刻</span><input aria-label={`${label}のリセット時刻`} type="time" disabled={locked} value={windowConfig?.reset_time ?? "00:00"} onChange={event => updateWindow({ reset_time: event.target.value })} /></label>
        <label className="fld"><span>週の目安時間</span><input aria-label={`${label}の週の目安時間`} type="number" min="0.1" step="0.1" disabled={locked} value={windowConfig?.weekly_budget_hours ?? ""} onChange={event => updateWindow({ weekly_budget_hours: event.target.value === "" ? null : Number(event.target.value) })} /></label>
      </section>
      <section>
        <PanelHeading label="応答" help={<p>この時間応答が無ければ、次の担当へ回します。0 は待ち続けます。</p>}>応答</PanelHeading>
        <label className="fld"><span>応答の待ち時間（分）</span><input aria-label={`${label}の応答の待ち時間`} type="number" min="0" max="1440" step="1" value={team.response_timeouts?.[p.id] ?? 0} onChange={event => onChange({ response_timeouts: { ...team.response_timeouts, [p.id]: Math.max(0, Math.min(1440, Number(event.target.value) || 0)) } })} /></label>
      </section>
      <section>
        <h4>直近 7 日</h4>
        <dl className="kv"><dt>成功</dt><dd>{p.success_7d ?? 0}</dd><dt>失敗</dt><dd>{p.failure_7d ?? 0}{lastFailure && `（最後: ${lastFailure}）`}</dd></dl>
      </section>
    </details>
    {onOpenLedger && <section>
      <h4>台帳 {ledgerRows.length}</h4>
      {ledgerRows.length ? <ul className="list">{ledgerRows.map(row => <li key={row.id}>
        <span className="grow">{row.label}{!row.values.enabled && " · 無効"}<br /><span className="s">{costTierLabels[row.values.cost_tier]} · 同時 {row.values.concurrency}</span></span>
        <span className="flex shrink-0 flex-col items-end"><ModelBenchmarkHistory ledgerId={row.id} label={row.label}/><button type="button" className="linkbtn" onClick={() => onOpenLedger(row.id)}>台帳で見る</button></span>
      </li>)}</ul> : <p className="hint">台帳にこの担当の行はありません。</p>}
    </section>}
    <section>
      <h4>入っている工程 {routes.length}</h4>
      {routes.length ? <ul className="list">{routes.map(route => <li key={`${route.role}-${route.tier}-${route.index}`}><span className="grow">{route.label}　{route.index + 1} 番目</span><span className="s">{route.model}</span><button type="button" className="linkbtn" onClick={() => onSelectRoute(route)}>選ぶ</button></li>)}</ul> : <p className="hint">どの工程にも入っていません。</p>}
      {specialtyMember && <p className="hint">成人向けチームの構成員です。</p>}
    </section>
  </>;
}
