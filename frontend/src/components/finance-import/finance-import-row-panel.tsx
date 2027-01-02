"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { AppSelect } from "@/components/ui/app-select";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import {
  personalFinanceApi,
  type FinanceEntrySource,
  type FinanceImportCandidate,
  type FinanceImportRow,
} from "@/components/personal-finance/personal-finance-api";
import {
  candidateKindLabel,
  confidenceLabel,
  financeErrorText,
  flagLabel,
  formatMinor,
  hasDuplicateSuspicion,
  matchReasonLabel,
  reviewReasonLabel,
  rowStatusLabel,
  sourceKindLabel,
  valuesComplete,
  type RowValues,
} from "./finance-import-labels";

export type RowDecision = "separate" | "same" | "hold";

type Props = Readonly<{
  batchRef: string;
  row: FinanceImportRow;
  values: RowValues;
  onValues: (values: RowValues) => void;
  decision: RowDecision | undefined;
  onDecision: (decision: RowDecision | undefined) => void;
  receiptIntent: string | undefined;
  onReceiptIntent: (receiptRef: string | undefined) => void;
  busy: boolean;
  onRegister: () => void;
  onExclude: () => void;
  onLink: (receiptRef: string) => void;
  onUnlink: (receiptRef: string) => void;
}>;

const CONFIDENCE_CLASS: Record<FinanceImportCandidate["confidence"], string> = {
  high: "border-destructive/40 text-destructive",
  medium: "border-warning/50 text-warning",
  low: "border-border text-muted-foreground",
};

function CandidateCard({ candidate }: { candidate: FinanceImportCandidate }) {
  return (
    <li className="space-y-1 rounded border p-2" data-testid="finance-import-candidate">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{candidateKindLabel(candidate.kind)}</span>
        <span className={`rounded border px-1.5 text-xs ${CONFIDENCE_CLASS[candidate.confidence]}`}>{confidenceLabel(candidate.confidence)}</span>
        {candidate.kind === "import_row" && candidate.line_no ? <span className="text-xs">行{candidate.line_no}</span> : null}
      </div>
      <p>
        {candidate.occurred_on}・{formatMinor(candidate.amount_minor, candidate.currency)}
        {candidate.account_alias ? `・${candidate.account_alias}` : ""}{candidate.description ? `・${candidate.description}` : ""}
      </p>
      <p className="text-xs text-muted-foreground">照合理由：{candidate.reasons.map(matchReasonLabel).join("・")}</p>
    </li>
  );
}

/** 選んだ取込行の詳細：元の行・登録内容の修正・照合候補・本人の判断（別物／同一／保留、レシート結び付け）。 */
export function FinanceImportRowPanel({
  batchRef, row, values, onValues, decision, onDecision, receiptIntent, onReceiptIntent,
  busy, onRegister, onExclude, onLink, onUnlink,
}: Props) {
  const [sourceText, setSourceText] = useState<string | null>(null);
  const [sourceError, setSourceError] = useState("");
  const [sources, setSources] = useState<FinanceEntrySource[] | null>(null);
  const [confirmExclude, setConfirmExclude] = useState(false);
  const registered = row.status === "registered";
  const settled = registered || row.status === "excluded" || row.status === "already_registered";
  const candidates = row.match.candidates;
  const receipts = candidates.filter((item) => item.kind === "receipt");
  const others = candidates.filter((item) => item.kind !== "receipt");
  const suspicious = hasDuplicateSuspicion(row);
  const blocking = row.review_reasons.length > 0;
  const complete = valuesComplete(values);
  const canRegister = row.selectable && !settled && !busy && complete && (!suspicious || decision === "separate");

  useEffect(() => {
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 行を切り替えたら、前の行の原文を残さない。
    setSourceText(null);
    setSourceError("");
    setConfirmExclude(false);
    void personalFinanceApi.importRowSource(batchRef, row.line_no, controller.signal).then((result) => {
      if (!controller.signal.aborted) setSourceText(result.text);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setSourceError(financeErrorText(error));
    });
    return () => controller.abort();
  }, [batchRef, row.line_no]);

  useEffect(() => {
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 登録済みでない行は出典の履歴を持たない。
    setSources(null);
    if (!registered) return () => controller.abort();
    void personalFinanceApi.entrySources(row.row_ref, controller.signal).then((result) => {
      if (!controller.signal.aborted) setSources(result.sources);
    }).catch(() => {
      if (!controller.signal.aborted) setSources([]);
    });
    return () => controller.abort();
  }, [registered, row.row_ref, row.match.candidates.length]);

  const change = (patch: Partial<RowValues>) => onValues({ ...values, ...patch });
  const decisionButton = (value: RowDecision, label: string) => (
    <Button type="button" size="sm" variant={decision === value ? "default" : "outline"} aria-pressed={decision === value}
      disabled={busy || settled} onClick={() => { onDecision(decision === value ? undefined : value); setConfirmExclude(false); }}>
      {label}
    </Button>
  );

  return (
    <section className="space-y-3 rounded-lg border p-3" aria-label={`行${row.line_no}の詳細`} data-testid="finance-import-row-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">行{row.line_no}</h3>
        <span className="rounded border px-1.5 text-xs">{rowStatusLabel(row.status)}</span>
        {row.flags.map((flag) => <span key={flag} className="rounded border px-1.5 text-xs">{flagLabel(flag)}</span>)}
      </div>

      <div>
        <p className="text-xs text-muted-foreground">元の明細ファイルの行</p>
        {sourceText !== null && <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded bg-muted p-2 text-xs" data-testid="finance-import-source-text">{sourceText}</pre>}
        {sourceText === null && !sourceError && <p className="text-xs">読み込み中…</p>}
        {sourceError && <p className="text-xs text-destructive">{sourceError}</p>}
      </div>

      {blocking && (
        <ul className="rounded border border-warning/40 p-2" aria-label="修正が必要な点">
          {row.review_reasons.map((reason) => <li key={reason}>{reviewReasonLabel(reason)}</li>)}
        </ul>
      )}

      {!settled && row.selectable && (
        <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
          <label className="grid gap-1">日付
            <Input type="date" aria-label="登録する日付" value={values.occurred_on} onChange={(event) => change({ occurred_on: event.target.value })} />
          </label>
          <label className="grid gap-1">区分
            <AppSelect aria-label="登録する区分" value={values.kind} onChange={(event) => change({ kind: event.currentTarget.value as RowValues["kind"] })}>
              <option value="">選んでください</option>
              <option value="expense">支出</option>
              <option value="income">収入</option>
            </AppSelect>
          </label>
          <label className="grid gap-1">金額（円・整数）
            <Input inputMode="numeric" aria-label="登録する金額" value={values.amount_minor ? String(values.amount_minor) : ""}
              onChange={(event) => change({ amount_minor: /^\d+$/.test(event.target.value) ? Number(event.target.value) : 0 })} />
          </label>
          <label className="grid gap-1">口座の別名
            <Input aria-label="登録する口座別名" maxLength={64} value={values.account_alias} onChange={(event) => change({ account_alias: event.target.value })} />
          </label>
          <label className="grid gap-1">分類
            <Input aria-label="登録する分類" maxLength={80} value={values.category ?? ""} onChange={(event) => change({ category: event.target.value || null })} />
          </label>
          <label className="grid gap-1">内容
            <Input aria-label="登録する内容" maxLength={200} value={values.description ?? ""} onChange={(event) => change({ description: event.target.value || null })} />
          </label>
        </fieldset>
      )}

      {others.length > 0 && (
        <div className="space-y-1">
          <h4 className="font-medium">重複の可能性がある明細</h4>
          <ul className="space-y-1">{others.map((candidate, index) => <CandidateCard key={`${candidate.kind}:${candidate.row_ref ?? index}`} candidate={candidate} />)}</ul>
        </div>
      )}

      {receipts.length > 0 && (
        <div className="space-y-1">
          <h4 className="font-medium">同じ購入に見えるレシート</h4>
          <ul className="space-y-2">
            {receipts.map((candidate) => {
              const ref = candidate.receipt_candidate_ref as string;
              return (
                <div key={ref} className="space-y-1">
                  <CandidateCard candidate={candidate} />
                  {registered ? (
                    <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => onLink(ref)}>このレシートを結び付ける</Button>
                  ) : (
                    <Button type="button" size="sm" variant={receiptIntent === ref ? "default" : "outline"} aria-pressed={receiptIntent === ref}
                      disabled={busy || settled} onClick={() => onReceiptIntent(receiptIntent === ref ? undefined : ref)}>
                      同じ購入として登録し、レシートを結び付ける
                    </Button>
                  )}
                </div>
              );
            })}
          </ul>
        </div>
      )}

      {registered && sources && (
        <div className="space-y-1" data-testid="finance-import-sources">
          <h4 className="font-medium">出典</h4>
          <ul className="space-y-1">
            {sources.map((source) => (
              <li key={`${source.source_ref}:${source.source_sha256}`} className="rounded border p-2">
                <p>{sourceKindLabel(source.kind)}{source.current ? "" : "（解除済み・履歴）"}</p>
                {(source.match_reasons ?? []).length > 0 && <p className="text-xs text-muted-foreground">照合理由：{(source.match_reasons ?? []).map(matchReasonLabel).join("・")}</p>}
                {source.kind === "receipt" && source.current && source.receipt_candidate_ref && (
                  <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => onUnlink(source.receipt_candidate_ref as string)}>結び付けを解除</Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {!settled && row.selectable && (
        <div className="space-y-2">
          {(suspicious || candidates.length > 0) && (
            <div className="flex flex-wrap items-center gap-2">
              {decisionButton("separate", "別物として登録")}
              {decisionButton("same", "同一の取引（登録しない）")}
              {decisionButton("hold", "保留")}
              <HelpPopover label="重複の判断">
                別物＝別の買い物として登録します。同一＝すでにある取引なので、この行は台帳に入れません（取り消せません）。保留＝何も変えず、あとで決めます。
              </HelpPopover>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <Button type="button" disabled={!canRegister} onClick={onRegister}>登録内容を確認</Button>
            {decision === "same" && others.length > 0 && !confirmExclude && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirmExclude(true)}>この行を登録しない</Button>
            )}
            {confirmExclude && (
              <>
                <Button type="button" variant="destructive" disabled={busy} onClick={onExclude}>登録しないことを確定（元に戻せません）</Button>
                <Button type="button" variant="outline" disabled={busy} onClick={() => setConfirmExclude(false)}>やめる</Button>
              </>
            )}
          </div>
          {suspicious && decision !== "separate" && <p className="text-xs text-muted-foreground">重複の疑いがあります。「別物として登録」を選ぶと登録できます。</p>}
        </div>
      )}
    </section>
  );
}
