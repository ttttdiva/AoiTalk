"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";
import { useEffect, useRef } from "react";
import { HelpPopover } from "@/components/ui/help-popover";
import { costTierLabels, executorLabel, PICK_ORDER_TEXT, resetPeriodLabels, type ExecutorState, type LedgerEntry, type ModelPriorityRule, type PriorityCreateItem, type Provider } from "./agent-map-model";
import { TemporaryModelPriorityPanel } from "./temporary-model-priority-panel";
import { StatePill } from "./agent-map-status";
import { ModelBenchmarkHistory } from "./model-benchmark-history";

export function AgentMapLedger({ ledger, providers, stateOf, focusId, priorities = [], clearingPriorityId = null, onClearPriority, onClearPriorities, onCreatePriority, creatingPriority = false }: {
  ledger: LedgerEntry[];
  providers: Provider[];
  stateOf: (p: Provider) => ExecutorState;
  /** The row to bring into view and mark (「台帳でこの行を見る」). */
  focusId?: string | null;
  priorities?: ModelPriorityRule[];
  clearingPriorityId?: string | null;
  onClearPriority?: (rule: ModelPriorityRule) => void;
  onClearPriorities?: (rules: ModelPriorityRule[]) => void;
  onCreatePriority?: (rules: PriorityCreateItem[]) => void;
  creatingPriority?: boolean;
}) {
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusId) return;
    const row = body.current?.querySelector<HTMLElement>(`tr[data-ledger-id="${CSS.escape(focusId)}"]`);
    row?.scrollIntoView?.({ block: "center" });
    row?.focus({ preventScroll: true });
  }, [focusId]);
  return <div className="ledger-view" ref={body} aria-label="モデルの台帳">
    <div className="ledger-head">
      <h2>モデルの台帳 <HelpPopover label="モデルの台帳">
        <p>{PICK_ORDER_TEXT}</p>
        <p>同時数は、同じモデルに同時に任せてよい仕事の数です。上限まで動いているときは、空いている候補に回します。</p>
      </HelpPopover></h2>
    </div>
    <TemporaryModelPriorityPanel ledger={ledger} providers={providers} priorities={priorities} clearingPriorityId={clearingPriorityId} onClearPriority={onClearPriority} onClearPriorities={onClearPriorities} onCreatePriority={onCreatePriority} creatingPriority={creatingPriority} />
    <div className="ledger-scroll">
      <table className="ledger">
        <thead><tr>
          <th scope="col">担当</th><th scope="col" className="model">モデル</th><th scope="col">費用の段</th>
          <th scope="col">性能点</th>
          <th scope="col">同時数</th><th scope="col">モデル設定</th>
        </tr></thead>
        <tbody>{ledger.map(entry => {
          const provider = providers.find(p => p.id === entry.executor);
          const name = provider ? executorLabel(provider) : entry.executor;
          return <tr key={entry.id} data-ledger-id={entry.id} tabIndex={-1} className={`${entry.enabled ? "" : "off"}${focusId === entry.id ? " is-selected" : ""}`}>
            <td className="who"><span className="row"><ProviderMark id={entry.executor} label={name} className="size-4" /><span>{name}</span>{entry.status_label || (provider && <StatePill state={stateOf(provider)} bare />)}</span></td>
            <td className="model"><span className="t">{entry.label}</span>{entry.note && <span className="s">{entry.note}</span>}<ModelBenchmarkHistory ledgerId={entry.id} label={entry.label}/></td>
            <td className="tier">{costTierLabels[entry.cost_tier]}{entry.reset_period === "weekly" && entry.cost_tier === "free_first" ? <span className="tier-note">{resetPeriodLabels.weekly}</span> : entry.reset_period === "daily" && entry.cost_tier !== "free_daily" ? <span className="tier-note">{resetPeriodLabels.daily}</span> : null}</td>
            <td>{entry.score ?? "未採点"}</td>
            <td className="num">{entry.concurrency}</td>
            <td>{entry.enabled ? "有効" : "無効"}</td>
          </tr>;
        })}</tbody>
      </table>
      {!ledger.length && <p className="hint">台帳を読み込めていません。</p>}
    </div>
  </div>;
}
