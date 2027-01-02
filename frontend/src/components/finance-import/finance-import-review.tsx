"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import {
  isAmbiguousFinanceWrite,
  newFinanceIdempotencyKey,
  personalFinanceApi,
  type FinanceImportBatchSummary,
  type FinanceImportRow,
  type FinanceImportSelection,
} from "@/components/personal-finance/personal-finance-api";
import {
  ROW_FILTERS,
  financeErrorText,
  formatSigned,
  hasDuplicateSuspicion,
  matchesFilter,
  rowStatusLabel,
  selectionRow,
  valuesComplete,
  valuesFromRow,
  type RowFilter,
  type RowValues,
} from "./finance-import-labels";
import { FinanceImportRegisterPanel } from "./finance-import-register-panel";
import { FinanceImportRowPanel, type RowDecision } from "./finance-import-row-panel";
import { FinanceReceiptLinkPanel } from "./finance-receipt-link-panel";

const EXCLUDE_REASON = "重複（同一の取引と判断）";
const MAPPING_FIELDS: ReadonlyArray<readonly [string, string]> = [
  ["date", "日付"], ["description", "内容"], ["amount", "金額"], ["deposit", "入金額"],
  ["withdrawal", "出金額"], ["account", "口座"], ["category", "分類"], ["memo", "メモ"],
];

type PendingMapping = Readonly<{
  fileName: string;
  contentBase64: string;
  provider: "auto" | "mf_me_csv" | "moneytree_csv";
  headers: string[];
  missing: string[];
  map: Record<string, string>;
}>;

type LinkTarget = Readonly<{ line: number; receiptRef: string; mode: "link" | "unlink" }>;

async function readBytes(file: File): Promise<Uint8Array> {
  if (typeof file.arrayBuffer === "function") return new Uint8Array(await file.arrayBuffer());
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error ?? new Error("file_read_failed"));
    reader.readAsArrayBuffer(file);
  });
}

function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
  }
  return btoa(binary);
}

function initialFilter(rows: FinanceImportRow[]): RowFilter {
  if (rows.some((row) => hasDuplicateSuspicion(row))) return "review";
  if (rows.some((row) => row.status === "needs_review")) return "needs_review";
  if (rows.some((row) => row.status === "new")) return "new";
  return "all";
}

/** 明細ファイルの取込と、重複候補の確認（同一／別物／保留）から登録・レシート結び付けまでの画面。 */
export function FinanceImportReview({ ownerKey }: Readonly<{ ownerKey: string }>) {
  const [batches, setBatches] = useState<FinanceImportBatchSummary[]>([]);
  const [batchRef, setBatchRef] = useState("");
  const [rows, setRows] = useState<FinanceImportRow[]>([]);
  const [loadingRows, setLoadingRows] = useState(false);
  const [rowsError, setRowsError] = useState("");
  const [filter, setFilter] = useState<RowFilter>("all");
  const [activeLine, setActiveLine] = useState<number | null>(null);
  const [checked, setChecked] = useState<number[]>([]);
  const [edits, setEdits] = useState<Record<number, RowValues>>({});
  const [decisions, setDecisions] = useState<Record<number, RowDecision>>({});
  const [intents, setIntents] = useState<Record<number, string>>({});
  const [registerLines, setRegisterLines] = useState<number[] | null>(null);
  const [linkTarget, setLinkTarget] = useState<LinkTarget | null>(null);
  const [provider, setProvider] = useState<"auto" | "mf_me_csv" | "moneytree_csv">("auto");
  const [defaultAlias, setDefaultAlias] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadMessage, setUploadMessage] = useState("");
  const [mapping, setMapping] = useState<PendingMapping | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const rowsEpoch = useRef(0);
  const excludeKeys = useRef<Record<number, string>>({});

  const loadBatches = useCallback(async (signal?: AbortSignal) => {
    const page = await personalFinanceApi.imports(signal);
    setBatches(page.batches);
    return page.batches;
  }, []);

  const loadRows = useCallback(async (ref: string, options?: { resetFilter?: boolean }) => {
    const epoch = ++rowsEpoch.current;
    setLoadingRows(true);
    setRowsError("");
    try {
      const page = await personalFinanceApi.importRows(ref);
      if (epoch !== rowsEpoch.current) return;
      setRows(page.rows);
      if (options?.resetFilter) setFilter(initialFilter(page.rows));
    } catch (error) {
      if (epoch === rowsEpoch.current) setRowsError(financeErrorText(error));
    } finally {
      if (epoch === rowsEpoch.current) setLoadingRows(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void personalFinanceApi.imports(controller.signal).then((page) => {
      if (!controller.signal.aborted) setBatches(page.batches);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setUploadMessage(financeErrorText(error));
    });
    return () => controller.abort();
  }, []);

  function resetWork() {
    setActiveLine(null);
    setChecked([]);
    setEdits({});
    setDecisions({});
    setIntents({});
    setRegisterLines(null);
    setLinkTarget(null);
    setNotice("");
  }

  function openBatch(ref: string) {
    setBatchRef(ref);
    resetWork();
    setRows([]);
    if (ref) void loadRows(ref, { resetFilter: true });
  }

  async function submitFile(input: {
    fileName: string; contentBase64: string; provider: PendingMapping["provider"];
    columnMap?: Record<string, string>;
  }) {
    setUploading(true);
    setUploadMessage("");
    try {
      const result = await personalFinanceApi.createImport({
        provider: input.provider,
        file_name: input.fileName,
        content_base64: input.contentBase64,
        column_map: input.columnMap && Object.keys(input.columnMap).length > 0 ? input.columnMap : null,
        default_account_alias: defaultAlias.trim() || null,
        idempotency_key: newFinanceIdempotencyKey(),
      });
      if (result.needs_mapping || !result.batch_ref) {
        setMapping({
          fileName: input.fileName, contentBase64: input.contentBase64, provider: input.provider,
          headers: result.headers, missing: result.missing_fields, map: { ...result.column_map },
        });
        setUploadMessage("列を自動では判別できませんでした。列の対応を選んでください。");
        return;
      }
      setMapping(null);
      setUploadMessage(result.replayed
        ? "同じファイルは取込済みです。登録済みの行は二重になりません。"
        : `取り込みました（${result.row_count}行）。`);
      await loadBatches();
      openBatch(result.batch_ref);
    } catch (error) {
      setUploadMessage(isAmbiguousFinanceWrite(error)
        ? "取込の結果が分かりません。同じファイルをもう一度選ぶと、二重にならず確認できます。"
        : financeErrorText(error));
    } finally {
      setUploading(false);
    }
  }

  async function onFile(file: File | undefined) {
    if (!file) return;
    if (file.size === 0) {
      setUploadMessage("ファイルが空です。");
      return;
    }
    const bytes = await readBytes(file);
    await submitFile({ fileName: file.name, contentBase64: toBase64(bytes), provider });
  }

  const visibleRows = useMemo(() => rows.filter((row) => matchesFilter(row, filter)), [rows, filter]);
  const activeRow = rows.find((row) => row.line_no === activeLine) ?? null;
  const valuesFor = (row: FinanceImportRow): RowValues => edits[row.line_no] ?? valuesFromRow(row);

  const selections = useMemo<FinanceImportSelection[]>(() => (registerLines ?? []).flatMap((line) => {
    const row = rows.find((item) => item.line_no === line);
    if (!row) return [];
    return [{
      line_no: line,
      row: selectionRow(edits[line] ?? valuesFromRow(row)),
      duplicate_confirmed: decisions[line] === "separate",
    }];
  }), [registerLines, rows, edits, decisions]);

  function checkedBlocker(): string {
    for (const line of checked) {
      const row = rows.find((item) => item.line_no === line);
      if (!row) continue;
      if (!valuesComplete(valuesFor(row))) return `行${line}：登録に必要な項目（日付・区分・金額・口座）を入力してください`;
      if (hasDuplicateSuspicion(row) && decisions[line] !== "separate") return `行${line}：重複の疑いがあります。別物として登録するかを選んでください`;
    }
    return "";
  }

  function toggleChecked(line: number) {
    setChecked((previous) => (previous.includes(line) ? previous.filter((item) => item !== line) : [...previous, line].sort((a, b) => a - b)));
  }

  async function afterWrite(message: string) {
    setNotice(message);
    await Promise.all([loadBatches().catch(() => undefined), batchRef ? loadRows(batchRef) : undefined]);
  }

  async function excludeActive() {
    if (!activeRow || busy) return;
    const line = activeRow.line_no;
    excludeKeys.current[line] ??= newFinanceIdempotencyKey();
    setBusy(true);
    try {
      await personalFinanceApi.excludeImportRow(batchRef, line, { reason: EXCLUDE_REASON, idempotency_key: excludeKeys.current[line] });
      delete excludeKeys.current[line];
      setDecisions((previous) => { const next = { ...previous }; delete next[line]; return next; });
      setChecked((previous) => previous.filter((item) => item !== line));
      await afterWrite(`行${line}は重複として登録しませんでした。`);
    } catch (error) {
      if (!isAmbiguousFinanceWrite(error)) delete excludeKeys.current[line];
      setNotice(isAmbiguousFinanceWrite(error) ? "結果が分かりません。もう一度押すと、二重にならず確認できます。" : financeErrorText(error));
    } finally {
      setBusy(false);
    }
  }

  async function onRegistered(lines: number[]) {
    const [first] = lines.filter((line) => intents[line]);
    const receiptRef = first === undefined ? undefined : intents[first];
    setRegisterLines(null);
    setChecked((previous) => previous.filter((line) => !lines.includes(line)));
    setDecisions((previous) => Object.fromEntries(Object.entries(previous).filter(([line]) => !lines.includes(Number(line)))));
    setEdits((previous) => Object.fromEntries(Object.entries(previous).filter(([line]) => !lines.includes(Number(line)))));
    setIntents((previous) => Object.fromEntries(Object.entries(previous).filter(([line]) => !lines.includes(Number(line)))));
    await afterWrite(`${lines.length}件を登録しました。`);
    if (first !== undefined && receiptRef) {
      setActiveLine(first);
      setLinkTarget({ line: first, receiptRef, mode: "link" });
    }
  }

  const counts = useMemo(() => Object.fromEntries(ROW_FILTERS.map((item) => [item.id, rows.filter((row) => matchesFilter(row, item.id)).length])), [rows]);
  const blocker = checkedBlocker();

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 text-sm" data-testid="finance-import-review" data-owner={ownerKey}>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">明細の取込と重複の確認</h1>
        <Link href="/personal-finance" className="text-primary underline">個人財務へ戻る</Link>
      </header>
      {notice && <p role="status" aria-live="polite" data-testid="finance-import-notice">{notice}</p>}

      <section className="space-y-3 rounded-lg border p-3" aria-labelledby="finance-import-upload-title">
        <div className="flex items-center gap-1">
          <h2 id="finance-import-upload-title" className="font-semibold">明細ファイルを取り込む</h2>
          <HelpPopover label="明細ファイルの取込">
            マネーフォワード ME・Moneytree が書き出すCSV（5MBまで）を読み込みます。取り込んだだけでは台帳は変わらず、確認して登録した行だけが記録されます。同じファイルを取り込み直しても、件数や金額は増えません。
          </HelpPopover>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <label className="grid gap-1">形式
            <AppSelect aria-label="明細の形式" value={provider} disabled={uploading} onChange={(event) => setProvider(event.currentTarget.value as typeof provider)}>
              <option value="auto">自動判別</option>
              <option value="mf_me_csv">マネーフォワード ME</option>
              <option value="moneytree_csv">Moneytree</option>
            </AppSelect>
          </label>
          <label className="grid gap-1">口座の別名（CSVに口座列が無いとき）
            <Input aria-label="既定の口座別名" maxLength={64} value={defaultAlias} disabled={uploading} onChange={(event) => setDefaultAlias(event.target.value)} />
          </label>
          <label className="grid gap-1">CSVファイル
            <Input type="file" accept=".csv,text/csv" aria-label="明細CSVを選択" disabled={uploading}
              onChange={(event) => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; void onFile(file); }} />
          </label>
        </div>
        {uploading && <p role="status">取り込んでいます…</p>}
        {uploadMessage && <p role="status" aria-live="polite">{uploadMessage}</p>}
        {mapping && (
          <fieldset className="grid gap-2 rounded border p-3 sm:grid-cols-2" aria-label="列の対応" disabled={uploading}>
            {MAPPING_FIELDS.map(([name, label]) => (
              <label key={name} className="grid gap-1">{label}の列
                <AppSelect aria-label={`${label}の列`} value={mapping.map[name] ?? ""}
                  onChange={(event) => { const value = event.currentTarget.value; setMapping({ ...mapping, map: { ...mapping.map, [name]: value } }); }}>
                  <option value="">使わない</option>
                  {mapping.headers.map((header) => <option key={header} value={header}>{header}</option>)}
                </AppSelect>
              </label>
            ))}
            <div className="sm:col-span-2">
              <Button type="button" disabled={uploading} onClick={() => void submitFile({
                fileName: mapping.fileName, contentBase64: mapping.contentBase64, provider: mapping.provider,
                columnMap: Object.fromEntries(Object.entries(mapping.map).filter(([, value]) => value)),
              })}>この対応で取り込む</Button>
            </div>
          </fieldset>
        )}
      </section>

      <section className="space-y-3 rounded-lg border p-3" aria-labelledby="finance-import-batches-title">
        <h2 id="finance-import-batches-title" className="font-semibold">取込済みのファイル</h2>
        {batches.length === 0 && <p>取込済みのファイルはありません。</p>}
        <ul className="space-y-1">
          {batches.map((batch) => (
            <li key={batch.batch_ref}>
              <Button type="button" variant={batch.batch_ref === batchRef ? "default" : "outline"} size="sm" aria-pressed={batch.batch_ref === batchRef} onClick={() => openBatch(batch.batch_ref)}>
                {batch.file_name}・{batch.row_count}行・登録{batch.registered_count}・除外{batch.excluded_count}
              </Button>
            </li>
          ))}
        </ul>
      </section>

      {batchRef && (
        <section className="space-y-3 rounded-lg border p-3" aria-labelledby="finance-import-rows-title">
          <h2 id="finance-import-rows-title" className="font-semibold">行の確認</h2>
          <div className="flex flex-wrap gap-2" role="group" aria-label="行の絞り込み">
            {ROW_FILTERS.map((item) => (
              <Button key={item.id} type="button" size="sm" variant={filter === item.id ? "default" : "outline"} aria-pressed={filter === item.id} onClick={() => setFilter(item.id)}>
                {item.label}（{counts[item.id]}）
              </Button>
            ))}
          </div>
          {loadingRows && <p role="status">読み込み中…</p>}
          {rowsError && (
            <div role="status" className="space-y-1">
              <p>行を読み込めませんでした：{rowsError}</p>
              <Button type="button" size="sm" variant="outline" onClick={() => void loadRows(batchRef)}>再読み込み</Button>
            </div>
          )}
          <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,26rem)]">
            <div className="space-y-2">
              {!loadingRows && !rowsError && visibleRows.length === 0 && <p>この条件に当てはまる行はありません。</p>}
              <ul className="space-y-1" data-testid="finance-import-rows">
                {visibleRows.map((row) => {
                  const settled = row.status === "registered" || row.status === "excluded" || row.status === "already_registered";
                  const selectable = row.selectable && !settled;
                  const held = decisions[row.line_no] === "hold";
                  return (
                    <li key={row.line_no} className={`flex items-start gap-2 rounded border p-2 ${row.line_no === activeLine ? "border-primary" : ""}`}>
                      <Checkbox aria-label={`行${row.line_no}を選択`} checked={checked.includes(row.line_no)} disabled={!selectable || busy} onCheckedChange={() => toggleChecked(row.line_no)} />
                      <button type="button" className="grid flex-1 gap-0.5 text-left" aria-label={`行${row.line_no}の詳細を開く`} onClick={() => setActiveLine(row.line_no)}>
                        <span>
                          行{row.line_no}・{(row.proposal as { occurred_on?: string }).occurred_on ?? "日付不明"}・{formatSigned(row)}
                          ・{(row.proposal as { description?: string | null }).description ?? "（内容なし）"}
                        </span>
                        <span className="text-xs text-muted-foreground">
                          {rowStatusLabel(row.status)}
                          {row.match.candidates.length > 0 ? `・候補${row.match.candidates.length}件` : ""}
                          {held ? "・保留中" : ""}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
              {checked.length > 0 && (
                <div className="space-y-1">
                  {blocker && <p role="status" className="text-xs text-muted-foreground">{blocker}</p>}
                  <Button type="button" disabled={!!blocker || busy} onClick={() => { setLinkTarget(null); setRegisterLines([...checked]); }}>
                    選択した{checked.length}件の登録内容を確認
                  </Button>
                </div>
              )}
            </div>
            <div className="space-y-3">
              {activeRow ? (
                <FinanceImportRowPanel
                  key={`${batchRef}:${activeRow.line_no}`}
                  batchRef={batchRef}
                  row={activeRow}
                  values={valuesFor(activeRow)}
                  onValues={(values) => setEdits((previous) => ({ ...previous, [activeRow.line_no]: values }))}
                  decision={decisions[activeRow.line_no]}
                  onDecision={(value) => setDecisions((previous) => {
                    const next = { ...previous };
                    if (value) next[activeRow.line_no] = value; else delete next[activeRow.line_no];
                    return next;
                  })}
                  receiptIntent={intents[activeRow.line_no]}
                  onReceiptIntent={(value) => setIntents((previous) => {
                    const next = { ...previous };
                    if (value) next[activeRow.line_no] = value; else delete next[activeRow.line_no];
                    return next;
                  })}
                  busy={busy}
                  onRegister={() => { setLinkTarget(null); setRegisterLines([activeRow.line_no]); }}
                  onExclude={() => void excludeActive()}
                  onLink={(receiptRef) => { setRegisterLines(null); setLinkTarget({ line: activeRow.line_no, receiptRef, mode: "link" }); }}
                  onUnlink={(receiptRef) => { setRegisterLines(null); setLinkTarget({ line: activeRow.line_no, receiptRef, mode: "unlink" }); }}
                />
              ) : (
                <p className="rounded border p-3 text-muted-foreground">行を選ぶと、元の行・照合候補・登録内容を確認できます。</p>
              )}
              {registerLines && selections.length > 0 && (
                <FinanceImportRegisterPanel
                  batchRef={batchRef}
                  selections={selections}
                  onCancel={() => setRegisterLines(null)}
                  onRegistered={() => void onRegistered(registerLines)}
                />
              )}
              {linkTarget && (
                <FinanceReceiptLinkPanel
                  key={`${linkTarget.mode}:${linkTarget.line}:${linkTarget.receiptRef}`}
                  batchRef={batchRef}
                  lineNo={linkTarget.line}
                  receiptRef={linkTarget.receiptRef}
                  mode={linkTarget.mode}
                  onCancel={() => setLinkTarget(null)}
                  onDone={() => { const mode = linkTarget.mode; setLinkTarget(null); void afterWrite(mode === "link" ? "レシートを結び付けました。" : "レシートの結び付けを解除しました。"); }}
                />
              )}
            </div>
          </div>
        </section>
      )}
    </div>
  );
}

/** ログイン中の本人が変わったら、画面の状態を作り直す（別の本人の明細を残さない）。 */
export function FinanceImportPage() {
  const ownerKey = useCurrentUserId()?.trim() || "";
  if (!ownerKey) return <p className="p-4" role="status">ログイン状態を確認してください</p>;
  return <FinanceImportReview key={ownerKey} ownerKey={ownerKey} />;
}
