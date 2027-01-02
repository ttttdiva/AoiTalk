"use client";
import { useEffect, useMemo, useState } from "react";
import { managedLocalRuntimeForSelection, localRuntimePrepared, strataRuntimePrepared, pyFetch, type LlmProviderCatalog, type LocalRuntimeStatus } from "../llm-model-section-types";
import { AppSelect } from "@/components/ui/app-select";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { pickerGroups } from "@/lib/model-picker";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { HelpPopover } from "@/components/ui/help-popover";
import type { ModelRoles, ModelRoute } from "@/lib/model-roles-api";
import { routeLabel } from "@/lib/model-roles-api";
import { routeBillingSuffix, type ProviderBilling } from "@/lib/model-role-billing";
import { billingKind, type ApprovalPolicy, type Catalog, type TaskDispatch } from "./agent-map-model";
import { choicePickerModel, hiddenPaid, modelChoices, routeKey } from "./inspector-model-choices";
import { agentMapAgentHref, useOpenAgent } from "./agent-map-links";
import { withBasePath } from "@/lib/base-path";
import type { EntryAgent } from "./inspector-fallback";

/** The Chat model; `billing: "paid"` only on a paid OpenAI / OpenRouter route. */
export type ChatModel = { provider: string; model: string; billing?: "paid" };
type ChatProps = { /** The default chat Agent (窓口), once read. */ entry?: EntryAgent | null; catalog: Catalog | null; primary: ChatModel; roles: ModelRoles["roles"]; pools?: string[]; billing?: ProviderBilling; onPrimaryChange: (value: ChatModel) => void; onRolesChange: (roles: ModelRoles["roles"]) => void; onOpenExecutor?: (id: string) => void };
const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", openrouter: "OpenRouter" };

/** Under a picker whose paid OpenAI / OpenRouter choices are hidden: where to allow them, one click away. */
export function PaidChoicesHint({ providers, onOpen }: { providers: string[]; onOpen?: (id: string) => void }) {
  if (!providers.length) return null;
  return <p className="hint">従量課金で使うには、{providers.map(id => PROVIDER_NAMES[id] ?? id).join("・")} の課金を「従量課金も可」にします。{providers.map(id => <button key={id} type="button" className="linkbtn paid-allow" onClick={() => onOpen?.(id)}>{providers.length > 1 ? `${PROVIDER_NAMES[id] ?? id} を` : ""}許可する →</button>)}</p>;
}
export const approvalLabels: Record<ApprovalPolicy, string> = { assisted_only: "支援作業モードのときだけ", always: "常に確認", never: "確認しない" };

export function InspectorChat({ entry, catalog, primary, roles, pools = [], billing = {}, onPrimaryChange, onRolesChange, onOpenExecutor }: ChatProps) {
  const billingContext = useFreeTeamBillingContext();
  const openAgent = useOpenAgent();
  const options = modelChoices(catalog, pools, billing, billingContext);
  const hidden = hiddenPaid(catalog, billing);
  const managed = useMemo(() => {
    const providers = catalog?.providers as unknown as LlmProviderCatalog[] | undefined;
    const projected = catalog?.chat_providers as unknown as LlmProviderCatalog[] | undefined;
    const result: { provider: string; model: string; runtime: string }[] = [];
    const choices = modelChoices(catalog);
    for (const provider of [...(providers ?? []), ...(projected ?? [])]) {
      for (const model of [...provider.models, ...(provider.chat_models ?? []), ...(provider.available_models ?? [])]) {
        const runtime = managedLocalRuntimeForSelection(provider, model, model.id);
        if (runtime && choices.some(choice => choice.route.kind === "llm" && choice.route.provider === provider.id && choice.route.model === model.id) && !result.some(item => item.provider === provider.id && item.model === model.id)) result.push({ provider: provider.id, model: model.id, runtime });
      }
    }
    return result;
  }, [catalog]);
  const [prepared, setPrepared] = useState<{ catalog: Catalog | null; values: Record<string, boolean> }>({ catalog: null, values: {} });
  useEffect(() => {
    let active = true;
    for (const item of managed) {
      const key = `${item.provider}:${item.model}`;
      void pyFetch<LocalRuntimeStatus>(`/llm/local-runtime/status?${new URLSearchParams({ model: item.model })}`).then(status => {
        if (active) setPrepared(current => ({ catalog, values: { ...(current.catalog === catalog ? current.values : {}), [key]: (item.runtime === "strata" ? strataRuntimePrepared(status) : localRuntimePrepared(status)) } }));
      }).catch(() => { if (active) setPrepared(current => ({ catalog, values: { ...(current.catalog === catalog ? current.values : {}), [key]: false } })); });
    }
    return () => { active = false; };
  }, [managed, catalog]);
  const unprepared = (route: ModelRoute) => route.kind === "llm" && managed.some(item => item.provider === route.provider && item.model === route.model) && (prepared.catalog !== catalog || prepared.values[`${route.provider}:${route.model}`] !== true);
  const llm = options.filter(option => option.route.kind === "llm");
  const hasUnprepared = llm.some(option => unprepared(option.route));
  const primaryKey = routeKey({ kind: "llm", ...primary });
  const fallbacks = roles.chat?.fallbacks ?? [];
  const update = (patch: Partial<NonNullable<ModelRoles["roles"]["chat"]>>) => onRolesChange({ ...roles, chat: { ...roles.chat, ...patch } });
  const find = (key: string): ModelRoute | undefined => llm.find(option => routeKey(option.route) === key)?.route ?? options.find(option => routeKey(option.route) === key)?.route;
  const current = llm.find(option => routeKey(option.route) === primaryKey);
  const primaryGroups = [
    ...(current ? [] : [{ label: "現在の設定", options: [{ value: primaryKey, label: `${primary.provider} · ${primary.model}${routeBillingSuffix(primary)}` }] }]),
    ...pickerGroups(llm.map(option => choicePickerModel(option, unprepared(option.route) ? { disabledReason: "未準備（言語モデル › 接続・ローカルで準備します）" } : {}))),
  ];
  const fallbackCandidates = options.filter(option => routeKey(option.route) !== primaryKey && !fallbacks.some(route => routeKey(route) === routeKey(option.route)));
  const fallbackGroups = pickerGroups(fallbackCandidates.map(option => choicePickerModel(option)));
  return <>
    <h3>全体の既定のモデル <HelpPopover label="全体の既定のモデル"><p>自分の経路を持たない Agent と、タイトル作りなどの裏方が使うモデルです。窓口（既定の会話の Agent）が自分の経路を持つときは、ここを変えても窓口の答えは変わりません。</p></HelpPopover></h3>
    {entry && <p className="hint am-entry-link">
      <a className="linkbtn" data-testid="entry-agent-link" href={withBasePath(agentMapAgentHref(entry.id))} onClick={event => { if (openAgent) { event.preventDefault(); openAgent(entry.id); } }}>窓口（{entry.name}）の経路を見る・変える →</a>
      {!entry.own && <span className="am-entry-same">窓口もここのモデルを使っています</span>}
    </p>}
    <section>
      <h4>モデル</h4>
      <div className="fld"><span>主モデル</span><SearchableSelect className="am-select" aria-label="全体の既定のモデル" value={primaryKey} groups={primaryGroups} onValueChange={value => { const route = find(value); if (route?.kind === "llm") onPrimaryChange({ provider: route.provider, model: route.model, ...(route.billing === "paid" ? { billing: "paid" as const } : {}) }); }} /></div>
      <p className="hint">いまは {current?.label ?? `${primary.provider} · ${primary.model}${routeBillingSuffix(primary)}`}{routeBillingSuffix(primary) ? "" : `（${billingKind(primary.provider, primary.model)}）`}。{hasUnprepared && "未準備のローカルのモデルは、言語モデル › 接続・ローカルで準備すると選べます。"}</p>
      <PaidChoicesHint providers={hidden} onOpen={onOpenExecutor} />
    </section>
    <section>
      <h4>予備（主モデルが使えないとき）</h4>
      {fallbacks.length ? <ul className="list">{fallbacks.map((route, index) => <li key={`${routeKey(route)}-${index}`}><span className="grow">{index + 1}. {options.find(option => routeKey(option.route) === routeKey(route))?.label ?? routeLabel(route)}</span><button type="button" className="linkbtn" onClick={() => update({ fallbacks: fallbacks.filter((_, i) => i !== index) })}>外す</button></li>)}</ul> : <p className="hint">予備はありません。</p>}
      <div className="act"><SearchableSelect className="am-select wide" aria-label="予備を追加" value="" placeholder="予備を追加…" groups={fallbackGroups} onValueChange={value => { const route = find(value); if (route) update({ fallbacks: [...fallbacks, route] }); }} /></div>
      <div className="fld"><span>従量課金の予備へ進んでよい</span><button type="button" className="switch" role="switch" aria-label="従量課金の予備へ進む" aria-checked={roles.chat?.allow_paid_fallback ?? false} onClick={() => update({ allow_paid_fallback: !roles.chat?.allow_paid_fallback })} /></div>
    </section>
  </>;
}

export function InspectorTask({ task, approval, onTaskChange, onApprovalChange }: { task?: TaskDispatch; approval?: ApprovalPolicy; onTaskChange: (value: TaskDispatch) => void; onApprovalChange: (value: ApprovalPolicy) => void }) {
  const value = task ?? { enabled: true, max_concurrent: 3, max_auto_retries: 2 };
  return <>
    <h3>Task の自動着手 <HelpPopover label="Task の自動着手"><p>Task を AoiDots やエージェントに割り当てると、優先度と期限の順に自動で始めます。</p></HelpPopover></h3>
    <section>
      <div className="fld"><span>割り当てられた Task を自動で始める</span><button type="button" className="switch" role="switch" aria-label="Task を自動で始める" aria-checked={value.enabled} onClick={() => onTaskChange({ ...value, enabled: !value.enabled })} /></div>
      <label className="fld"><span>同時に進める数</span><input aria-label="同時に進める数" type="number" min="1" max="10" value={value.max_concurrent} onChange={e => onTaskChange({ ...value, max_concurrent: Math.min(10, Math.max(1, Number(e.target.value) || 1)) })} /></label>
      <label className="fld"><span>失敗したときの自動やり直し</span><input aria-label="自動やり直し" type="number" min="0" max="5" value={value.max_auto_retries} onChange={e => onTaskChange({ ...value, max_auto_retries: Math.min(5, Math.max(0, Number(e.target.value) || 0)) })} /></label>
    </section>
    <section>
      <h4>作業中の確認</h4>
      <div className="fld"><span>確認の方針</span><AppSelect className="am-select" aria-label="確認の方針" value={approval ?? "assisted_only"} onValueChange={next => onApprovalChange(next as ApprovalPolicy)}><option value="assisted_only">支援作業モードのときだけ（既定）</option><option value="always">常に確認する</option><option value="never">確認しない</option></AppSelect></div>
    </section>
  </>;
}
