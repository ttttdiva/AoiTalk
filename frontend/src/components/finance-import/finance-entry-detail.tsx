"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  isAmbiguousFinanceWrite,
  newFinanceIdempotencyKey,
  personalFinanceApi,
  type FinanceEntry,
  type FinanceEntryCorrectionPreview,
  type FinanceEntryCorrectionValues,
  type FinanceEntrySource,
} from "@/components/personal-finance/personal-finance-api";
import { financeErrorText, formatMinor, matchReasonLabel, sourceKindLabel } from "./finance-import-labels";

type Draft = {
  occurred_on: string;
  kind: "income" | "expense";
  amount_minor: number;
  account_alias: string;
  category: string;
  description: string;
  memo: string;
};

const FIELD_LABELS: Record<string, string> = {
  occurred_on: "日付", kind: "区分", amount_minor: "金額", currency: "通貨",
  account_alias: "口座", category: "分類", description: "内容", memo: "メモ",
};

function draftOf(entry: FinanceEntry): Draft {
  return {
    occurred_on: entry.occurred_on,
    kind: entry.kind === "income" ? "income" : "expense",
    amount_minor: entry.amount_minor,
    account_alias: entry.account_alias,
    category: entry.category ?? "",
    description: entry.description ?? "",
    memo: entry.memo ?? "",
  };
}

/** 変えた項目だけの訂正値。分類・内容・メモは空にすると null（空にする）。 */
function patchOf(entry: FinanceEntry, draft: Draft): FinanceEntryCorrectionValues {
  const before = draftOf(entry);
  const patch: FinanceEntryCorrectionValues = {};
  if (draft.occurred_on !== before.occurred_on) patch.occurred_on = draft.occurred_on;
  if (draft.kind !== before.kind) patch.kind = draft.kind;
  if (draft.amount_minor !== before.amount_minor) patch.amount_minor = draft.amount_minor;
  if (draft.account_alias.trim() !== before.account_alias) patch.account_alias = draft.account_alias.trim();
  for (const name of ["category", "description", "memo"] as const) {
    if (draft[name].trim() !== before[name]) patch[name] = draft[name].trim() || null;
  }
  return patch;
}

function validPatch(patch: FinanceEntryCorrectionValues, draft: Draft): boolean {
  if (Object.keys(patch).length === 0) return false;
  return /^\d{4}-\d{2}-\d{2}$/.test(draft.occurred_on) && Number.isSafeInteger(draft.amount_minor) && draft.amount_minor > 0
    && draft.account_alias.trim().length > 0 && draft.account_alias.trim().length <= 64;
}

/** 記録済み明細の出典（明細ファイルの行・レシート、照合理由）と、本人の確認つきの訂正。 */
export function FinanceEntryDetail({ entry, onChanged }: Readonly<{ entry: FinanceEntry; onChanged: () => void }>) {
  const [open, setOpen] = useState(false);
  const [sources, setSources] = useState<FinanceEntrySource[] | null>(null);
  const [sourcesError, setSourcesError] = useState("");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Draft>(() => draftOf(entry));
  const [preview, setPreview] = useState<FinanceEntryCorrectionPreview | null>(null);
  const [previewPatch, setPreviewPatch] = useState("");
  const [key, setKey] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [message, setMessage] = useState("");
  const confirmId = useId();
  const epoch = useRef(0);
  const patch = patchOf(entry, draft);
  const patchKey = JSON.stringify(patch);
  const previewCurrent = !!preview && previewPatch === patchKey;

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const current = ++epoch.current;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 開くたびに最新の出典を読み直す。
    setSourcesError("");
    void personalFinanceApi.entrySources(entry.row_ref, controller.signal).then((result) => {
      if (!controller.signal.aborted && current === epoch.current) setSources(result.sources);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted && current === epoch.current) setSourcesError(financeErrorText(error));
    });
    return () => controller.abort();
  }, [open, entry.row_ref]);

  function change(next: Partial<Draft>) {
    setDraft((previous) => ({ ...previous, ...next }));
    setPreview(null);
    setConfirmed(false);
    setUnknown(false);
    setMessage("");
  }

  async function prepare() {
    if (busy || !validPatch(patch, draft)) return;
    setBusy(true);
    setMessage("");
    try {
      const result = await personalFinanceApi.previewCorrection(entry.row_ref, patch);
      setPreview(result);
      setPreviewPatch(patchKey);
      setKey(newFinanceIdempotencyKey());
      setConfirmed(false);
    } catch (error) {
      setMessage(financeErrorText(error));
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    if (!preview || !previewCurrent || !confirmed || busy) return;
    setBusy(true);
    try {
      await personalFinanceApi.correctEntry(entry.row_ref, {
        row: patch, confirmed_digest: preview.confirmed_digest, owner_confirmed: true, idempotency_key: key,
      });
      setEditing(false);
      setPreview(null);
      setUnknown(false);
      onChanged();
    } catch (error) {
      if (isAmbiguousFinanceWrite(error)) {
        setUnknown(true);
        setMessage("訂正の結果が分かりません。同じ内容で確認し直せます（二重には訂正されません）。");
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

  return (
    <div className="space-y-2">
      <Button type="button" size="sm" variant="outline" aria-expanded={open} aria-label={`${entry.occurred_on} ${entry.amount_minor}の出典と訂正`} onClick={() => setOpen((value) => !value)}>
        出典・訂正
      </Button>
      {open && (
        <div className="space-y-3 rounded border p-2" data-testid="finance-entry-detail">
          <div className="space-y-1">
            <h4 className="font-medium">出典</h4>
            {sourcesError && <p role="status" className="text-xs text-destructive">{sourcesError}</p>}
            {!sources && !sourcesError && <p className="text-xs">読み込み中…</p>}
            {sources && sources.length === 0 && <p className="text-xs">この明細に出典はありません（手入力）。</p>}
            <ul className="space-y-1">
              {sources?.map((source) => (
                <li key={`${source.source_ref}:${source.source_sha256}`} className="rounded border p-1.5">
                  <p>
                    {sourceKindLabel(source.kind)}{source.current ? "" : "（解除済み・履歴）"}
                    {source.locator && typeof (source.locator as { line?: unknown }).line === "number" ? `・${(source.locator as { line: number }).line}行目` : ""}
                  </p>
                  {(source.match_reasons ?? []).length > 0 && <p className="text-xs text-muted-foreground">照合理由：{(source.match_reasons ?? []).map(matchReasonLabel).join("・")}</p>}
                </li>
              ))}
            </ul>
          </div>

          {!editing ? (
            <Button type="button" size="sm" variant="outline" onClick={() => { setDraft(draftOf(entry)); setPreview(null); setMessage(""); setEditing(true); }}>この明細を訂正</Button>
          ) : (
            <div className="space-y-2" data-testid="finance-entry-correction">
              <h4 className="font-medium">訂正</h4>
              <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
                <label className="grid gap-1">日付
                  <Input type="date" aria-label="訂正後の日付" value={draft.occurred_on} onChange={(event) => change({ occurred_on: event.target.value })} />
                </label>
                <label className="grid gap-1">区分
                  <AppSelect aria-label="訂正後の区分" value={draft.kind} onChange={(event) => change({ kind: event.currentTarget.value as Draft["kind"] })}>
                    <option value="expense">支出</option>
                    <option value="income">収入</option>
                  </AppSelect>
                </label>
                <label className="grid gap-1">金額（最小単位の整数）
                  <Input inputMode="numeric" aria-label="訂正後の金額" value={draft.amount_minor ? String(draft.amount_minor) : ""}
                    onChange={(event) => change({ amount_minor: /^\d+$/.test(event.target.value) ? Number(event.target.value) : 0 })} />
                </label>
                <label className="grid gap-1">口座の別名
                  <Input aria-label="訂正後の口座別名" maxLength={64} value={draft.account_alias} onChange={(event) => change({ account_alias: event.target.value })} />
                </label>
                <label className="grid gap-1">分類
                  <Input aria-label="訂正後の分類" maxLength={80} value={draft.category} onChange={(event) => change({ category: event.target.value })} />
                </label>
                <label className="grid gap-1">内容
                  <Input aria-label="訂正後の内容" maxLength={200} value={draft.description} onChange={(event) => change({ description: event.target.value })} />
                </label>
                <label className="grid gap-1 sm:col-span-2">メモ
                  <Input aria-label="訂正後のメモ" maxLength={200} value={draft.memo} onChange={(event) => change({ memo: event.target.value })} />
                </label>
              </fieldset>
              {message && <p role="status" aria-live="polite" className="text-destructive">{message}</p>}
              {previewCurrent && preview && (
                <div className="space-y-2 rounded border p-2" data-testid="finance-entry-correction-preview">
                  <p>
                    変更する項目：{preview.changed_fields.map((name) => FIELD_LABELS[name] ?? name).join("・")}
                  </p>
                  <p>
                    訂正後：{String(preview.row.occurred_on)}・{preview.row.kind === "income" ? "収入" : "支出"}・
                    {formatMinor(Number(preview.row.amount_minor), String(preview.row.currency))}・{String(preview.row.account_alias)}
                  </p>
                  <p className="text-xs text-muted-foreground">元の行と出典は履歴に残り、一覧と集計には訂正後の行だけが入ります。</p>
                  <div className="flex items-center gap-2">
            <Checkbox id={confirmId} checked={confirmed} disabled={busy} onCheckedChange={(value) => setConfirmed(value === true)} aria-label="訂正内容を本人が確認しました" />
            <label htmlFor={confirmId}>訂正内容を本人が確認しました</label>
          </div>
                </div>
              )}
              <div className="flex flex-wrap gap-2">
                {!previewCurrent && (
                  <Button type="button" disabled={busy || !validPatch(patch, draft)} onClick={() => void prepare()}>訂正内容を確認</Button>
                )}
                {previewCurrent && (
                  <Button type="button" disabled={busy || !confirmed} onClick={() => void submit()}>{unknown ? "同じ内容で再確認して訂正" : "訂正を記録"}</Button>
                )}
                <Button type="button" variant="outline" disabled={busy} onClick={() => { setEditing(false); setPreview(null); setMessage(""); }}>やめる</Button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
