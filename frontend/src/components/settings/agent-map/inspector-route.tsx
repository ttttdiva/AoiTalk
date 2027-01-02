"use client";

import { HelpPopover } from "@/components/ui/help-popover";
import { costTierLabels, executorLabel, PICK_ORDER_TEXT, providerId, routeBlockedReason, type ExecutorState, type LedgerValues, type PreviewRoute, type Provider } from "./agent-map-model";

/** The ledger row a preview card came from. */
export type RouteLedgerRow = { id: string; label: string; values: LedgerValues };

export function RouteInspector({ route, index, cellLabel, provider, state, blocked, noWork = false, modelText, ledger, onOpenExecutor, onOpenLedger }: {
  route: PreviewRoute; index: number; cellLabel: string; provider: Provider | undefined; state: ExecutorState; blocked: boolean; noWork?: boolean; modelText: string;
  /** The ledger row of this card; absent for a candidate the server adds by itself (e.g. the Free Team pool). */
  ledger?: RouteLedgerRow;
  onOpenExecutor: () => void; onOpenLedger: (id?: string) => void;
}) {
  const executor = providerId(route);
  const label = provider ? executorLabel(provider) : executor;
  const reserve = route.route_stage === "reserve";
  return <>
    <h3>{index + 1} 番目　{label} <HelpPopover label="並びの決まり"><p>この枠の並びは台帳から自動で決まります（{PICK_ORDER_TEXT}）。枠切れの担当は除外し、同時数の上限まで動いている担当は空いている担当に譲ります。</p></HelpPopover></h3>
    <p className="sub">{modelText} · {cellLabel}{reserve ? " · 予備の段" : ""}</p>
    {state.key !== "ready" && <div className={`why ${state.tone}`}><b>{state.word}</b>{state.why}{state.fix && <><br /><span className="fix">直し方: {state.fix}</span></>}</div>}
    {noWork && <div className="why neutral"><b>PC 作業不可</b>この担当は PC 作業を「作業不可」にしているため、この工程では飛ばされます。<br /><span className="fix">直し方: <button type="button" className="linkbtn" onClick={onOpenExecutor}>{label} のパネル</button>で「作業可能」にします。</span></div>}
    {blocked && <div className="why neutral"><b>課金設定で止まる</b>{routeBlockedReason(route, label)}<br /><span className="fix">直し方: <button type="button" className="linkbtn" onClick={onOpenExecutor}>{label} のパネル</button>で課金を見直します。</span></div>}
    <section>
      <h4>台帳</h4>
      {ledger ? <dl className="kv">
        <dt>モデル</dt><dd>{ledger.label}</dd>
        <dt>費用の段</dt><dd>{costTierLabels[ledger.values.cost_tier]}</dd>
        <dt>性能点</dt><dd>{route.score ?? "未採点"}</dd>
        <dt>同時数</dt><dd>{ledger.values.concurrency}</dd>
        <dt>段</dt><dd>{reserve ? "予備の段（最後に試す）" : "通常"}</dd>
      </dl> : <p className="hint">{reserve ? "予備の段にサーバーが足す候補です（台帳の行はありません）。" : "台帳の行がない候補です。"}</p>}
      <div className="act"><button type="button" className="tb-btn" onClick={() => onOpenLedger(ledger?.id)}>{ledger ? "台帳でこの行を見る" : "台帳を開く"}</button></div>
    </section>
    <section>
      <h4>担当</h4>
      <button type="button" className="linkbtn" onClick={onOpenExecutor}>{label} の詳細（利用枠・待ち時間・課金）→</button>
    </section>
  </>;
}
