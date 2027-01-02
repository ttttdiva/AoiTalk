"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  isAmbiguousFinanceWrite,
  newFinanceIdempotencyKey,
  personalFinanceApi,
  type FinanceImportRegisterPreview,
  type FinanceImportRegisterResult,
  type FinanceImportSelection,
} from "@/components/personal-finance/personal-finance-api";
import { financeErrorText, formatMinor, matchReasonLabel } from "./finance-import-labels";

type Props = Readonly<{
  batchRef: string;
  selections: FinanceImportSelection[];
  onCancel: () => void;
  onRegistered: (result: FinanceImportRegisterResult) => void;
}>;

type Operation = Readonly<{ digest: string; key: string }>;

/**
 * 選んだ行を台帳へ登録する前の確認。確認値（digest）と冪等キーは確認ごとに1組で、
 * 結果が不明なときは同じ組で再送する（二重に登録しない）。本人が内容を確認して初めて登録できる。
 */
export function FinanceImportRegisterPanel({ batchRef, selections, onCancel, onRegistered }: Props) {
  const [preview, setPreview] = useState<FinanceImportRegisterPreview | null>(null);
  const [operation, setOperation] = useState<Operation | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [unknown, setUnknown] = useState(false);
  const [message, setMessage] = useState("");
  const confirmId = useId();
  const epoch = useRef(0);
  const selectionKey = JSON.stringify(selections);

  useEffect(() => {
    const current = ++epoch.current;
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 選択内容が変わったら、古い確認値を使えないよう先に捨てる。
    setPreview(null);
    setOperation(null);
    setConfirmed(false);
    setUnknown(false);
    setMessage("");
    setLoading(true);
    void personalFinanceApi.previewImportRegister(batchRef, { selections }).then((result) => {
      if (controller.signal.aborted || current !== epoch.current) return;
      setPreview(result);
      setOperation({ digest: result.confirmation_digest, key: newFinanceIdempotencyKey() });
    }).catch((error: unknown) => {
      if (controller.signal.aborted || current !== epoch.current) return;
      setMessage(financeErrorText(error));
    }).finally(() => {
      if (!controller.signal.aborted && current === epoch.current) setLoading(false);
    });
    return () => controller.abort();
    // selections は selectionKey で比較する（同じ内容の再描画で確認をやり直さない）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [batchRef, selectionKey]);

  const needsDuplicateChoice = !!preview && preview.rows.some((row) => row.duplicate_required && !row.duplicate_confirmed);

  async function register() {
    if (!operation || !confirmed || busy || needsDuplicateChoice) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await personalFinanceApi.registerImport(batchRef, {
        selections,
        confirmation_digest: operation.digest,
        owner_confirmed: true,
        idempotency_key: operation.key,
      });
      onRegistered(result);
    } catch (error) {
      if (isAmbiguousFinanceWrite(error)) {
        setUnknown(true);
        setMessage("登録の結果が分かりません。同じ内容で確認し直せます（二重には登録されません）。");
      } else {
        setUnknown(false);
        setOperation(null);
        setPreview(null);
        setConfirmed(false);
        setMessage(financeErrorText(error));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 rounded-lg border p-3" aria-label="登録内容の確認" data-testid="finance-import-register-panel">
      <h3 className="font-semibold">登録内容の確認（{selections.length}件）</h3>
      {loading && <p role="status">確認値を作成しています…</p>}
      {message && <p role="status" aria-live="polite" className="text-destructive">{message}</p>}
      {preview && (
        <>
          <ul className="space-y-1">
            {preview.rows.map((row) => {
              const values = row.row as Record<string, string | number | null>;
              return (
                <li key={row.line_no} className="rounded border p-2" data-testid={`finance-import-register-row-${row.line_no}`}>
                  <p>
                    行{row.line_no}・{String(values.occurred_on)}・{values.kind === "income" ? "収入" : "支出"}・
                    {formatMinor(Number(values.amount_minor), String(values.currency))}・{String(values.account_alias)}
                    {values.description ? `・${String(values.description)}` : ""}
                  </p>
                  {row.duplicate_required && (
                    <p className={row.duplicate_confirmed ? "text-amber-700" : "text-destructive"}>
                      {row.duplicate_confirmed
                        ? `重複の疑いを確認済み（別物として登録）：${(row.match.candidates[0]?.reasons ?? []).map(matchReasonLabel).join("・")}`
                        : "重複の疑いがあります。別物として登録するかを選んでください"}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
          <div className="flex items-center gap-2">
            <Checkbox id={confirmId} checked={confirmed} disabled={busy} onCheckedChange={(value) => setConfirmed(value === true)} aria-label="表示内容を本人が確認しました" />
            <label htmlFor={confirmId}>表示内容を本人が確認しました</label>
          </div>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="button" disabled={busy || !preview || !confirmed || needsDuplicateChoice} onClick={() => void register()}>
          {unknown ? "同じ内容で再確認して登録" : "この内容で登録"}
        </Button>
        <Button type="button" variant="outline" disabled={busy} onClick={onCancel}>閉じる</Button>
      </div>
    </section>
  );
}
