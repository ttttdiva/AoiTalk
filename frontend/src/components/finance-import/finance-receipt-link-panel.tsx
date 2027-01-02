"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  isAmbiguousFinanceWrite,
  newFinanceIdempotencyKey,
  personalFinanceApi,
  type FinanceReceiptLinkPreview,
} from "@/components/personal-finance/personal-finance-api";
import { financeErrorText, formatMinor, matchReasonLabel } from "./finance-import-labels";

type Props = Readonly<{
  batchRef: string;
  lineNo: number;
  receiptRef: string;
  mode: "link" | "unlink";
  onDone: () => void;
  onCancel: () => void;
}>;

/**
 * 登録済みの明細へレシートを結び付ける／外す確認。金額は変わらず、元の出典は残る。
 * 確認値と冪等キーは確認ごとに1組で、結果が不明なときは同じ組で再送する。
 */
export function FinanceReceiptLinkPanel({ batchRef, lineNo, receiptRef, mode, onDone, onCancel }: Props) {
  const [preview, setPreview] = useState<FinanceReceiptLinkPreview | null>(null);
  const [key, setKey] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [unknown, setUnknown] = useState(false);
  const [message, setMessage] = useState("");
  const confirmId = useId();
  const epoch = useRef(0);
  const linking = mode === "link";

  useEffect(() => {
    const current = ++epoch.current;
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 対象が変わったら、古い確認値を使えないよう先に捨てる。
    setPreview(null);
    setConfirmed(false);
    setUnknown(false);
    setMessage("");
    setLoading(true);
    const request = { receipt_candidate_ref: receiptRef };
    const load = linking
      ? personalFinanceApi.previewReceiptLink(batchRef, lineNo, request)
      : personalFinanceApi.previewReceiptUnlink(batchRef, lineNo, request);
    void load.then((result) => {
      if (controller.signal.aborted || current !== epoch.current) return;
      setPreview(result);
      setKey(newFinanceIdempotencyKey());
    }).catch((error: unknown) => {
      if (controller.signal.aborted || current !== epoch.current) return;
      setMessage(financeErrorText(error));
    }).finally(() => {
      if (!controller.signal.aborted && current === epoch.current) setLoading(false);
    });
    return () => controller.abort();
  }, [batchRef, lineNo, receiptRef, linking]);

  async function submit() {
    if (!preview || !confirmed || busy) return;
    setBusy(true);
    setMessage("");
    const body = {
      receipt_candidate_ref: receiptRef,
      confirmed_digest: preview.confirmed_digest,
      owner_confirmed: true as const,
      idempotency_key: key,
    };
    try {
      if (linking) await personalFinanceApi.linkReceipt(batchRef, lineNo, body);
      else await personalFinanceApi.unlinkReceipt(batchRef, lineNo, body);
      onDone();
    } catch (error) {
      if (isAmbiguousFinanceWrite(error)) {
        setUnknown(true);
        setMessage("結果が分かりません。同じ内容で確認し直せます（二重には追記されません）。");
      } else {
        setUnknown(false);
        setPreview(null);
        setConfirmed(false);
        setMessage(financeErrorText(error));
      }
    } finally {
      setBusy(false);
    }
  }

  const title = linking ? "レシートを結び付ける" : "レシートの結び付けを解除";
  return (
    <section className="space-y-2 rounded-lg border p-3" aria-label={title} data-testid="finance-receipt-link-panel">
      <h3 className="font-semibold">{title}（行{lineNo}）</h3>
      {loading && <p role="status">確認値を作成しています…</p>}
      {message && <p role="status" aria-live="polite" className="text-destructive">{message}</p>}
      {preview && (
        <>
          <p>
            金額は変わりません：{formatMinor(Number(preview.row.amount_minor), String(preview.row.currency))}
            （{String(preview.row.occurred_on)}）。元の明細ファイルの行と、これまでの出典は履歴として残ります。
          </p>
          <ul className="space-y-1">
            <li>{preview.source.mime_type === "text/csv" ? "明細ファイルの行" : String(preview.source.mime_type)}（元の出典）</li>
            {preview.additional_sources.map((source) => (
              <li key={`${String(source.source_ref)}:${String(source.source_sha256)}`}>
                {String(source.mime_type)}（結び付け済みのレシート）
                {Array.isArray(source.match_reasons) && source.match_reasons.length > 0
                  ? `：${(source.match_reasons as string[]).map(matchReasonLabel).join("・")}` : ""}
              </li>
            ))}
          </ul>
          <div className="flex items-center gap-2">
            <Checkbox id={confirmId} checked={confirmed} disabled={busy} onCheckedChange={(value) => setConfirmed(value === true)} aria-label="表示内容を本人が確認しました" />
            <label htmlFor={confirmId}>表示内容を本人が確認しました</label>
          </div>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={busy || !preview || !confirmed} onClick={() => void submit()}>
          {unknown ? "同じ内容で再確認して実行" : linking ? "結び付ける" : "解除する"}
        </Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onCancel}>閉じる</Button>
      </div>
    </section>
  );
}
