import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Pressable, StyleSheet, View } from "react-native";
import * as DocumentPicker from "expo-document-picker";
import * as FileSystem from "expo-file-system";
import {
  ActivityIndicator,
  Button,
  Checkbox,
  Chip,
  Divider,
  SegmentedButtons,
  Surface,
  Text,
  TextInput,
} from "react-native-paper";
import {
  newFinanceIdempotencyKey,
  personalFinanceApi,
  utf8ToBase64,
  type FinanceImportBatchSummary,
  type FinanceImportCandidate,
  type FinanceImportRegisterPreview,
  type FinanceImportRow,
  type FinanceReceiptLinkPreview,
} from "../../lib/personal-finance-api";
import {
  ROW_FILTERS,
  candidateKindLabel,
  confidenceLabel,
  financeErrorText,
  formatMinor,
  formatSigned,
  hasDuplicateSuspicion,
  matchReasonLabel,
  matchesFilter,
  reviewReasonLabel,
  rowStatusLabel,
  selectionRow,
  valuesComplete,
  valuesFromRow,
  type RowFilter,
  type RowValues,
} from "./finance-import-labels";

type ProviderChoice = "auto" | "mf_me_csv" | "moneytree_csv";

type Props = {
  onRegisteredOrChanged: () => void;
};

export function FinanceImportReviewPanel({ onRegisteredOrChanged }: Props) {
  const [batches, setBatches] = useState<FinanceImportBatchSummary[]>([]);
  const [selectedBatchRef, setSelectedBatchRef] = useState<string | null>(null);
  const [rows, setRows] = useState<FinanceImportRow[]>([]);
  const [filter, setFilter] = useState<RowFilter>("all");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // CSV 入力状態
  const [provider, setProvider] = useState<ProviderChoice>("auto");
  const [showPasteBox, setShowPasteBox] = useState(false);
  const [pasteFileName, setPasteFileName] = useState("statement.csv");
  const [pasteCsvText, setPasteCsvText] = useState("");

  // 選択中の行編集・確認状態
  const [activeLineNo, setActiveLineNo] = useState<number | null>(null);
  const [drafts, setDrafts] = useState<Record<number, RowValues>>({});
  const [dupConfirmed, setDupConfirmed] = useState<Record<number, boolean>>({});
  const [checkedLines, setCheckedLines] = useState<Record<number, boolean>>({});
  const [sourceText, setSourceText] = useState<{ lineNo: number; text: string } | null>(null);

  // 登録プレビュー・確定
  const [regPreview, setRegPreview] = useState<FinanceImportRegisterPreview | null>(null);
  const [regConfirmed, setRegConfirmed] = useState(false);
  const [regKey, setRegKey] = useState<string | null>(null);

  // レシート結び付け／解除プレビュー
  const [receiptPreview, setReceiptPreview] = useState<{
    mode: "link" | "unlink";
    lineNo: number;
    candidateRef: string;
    data: FinanceReceiptLinkPreview;
    key: string;
  } | null>(null);
  const [receiptConfirmed, setReceiptConfirmed] = useState(false);

  const loadRows = useCallback(async (batchRef: string) => {
    const page = await personalFinanceApi.importRows(batchRef);
    setRows(page.rows);
    const nextDrafts: Record<number, RowValues> = {};
    for (const row of page.rows) {
      nextDrafts[row.line_no] = valuesFromRow(row);
    }
    setDrafts(nextDrafts);
    setDupConfirmed({});
    setCheckedLines({});
    setRegPreview(null);
    setRegConfirmed(false);
    setReceiptPreview(null);
    setSourceText(null);
    const hasDup = page.rows.some((r) => hasDuplicateSuspicion(r));
    setFilter(hasDup ? "review" : "all");
  }, []);

  const loadBatches = useCallback(async (preferBatchRef?: string | null) => {
    setLoading(true);
    setError(null);
    try {
      const page = await personalFinanceApi.imports();
      setBatches(page.batches);
      const target = preferBatchRef ?? selectedBatchRef ?? page.batches[0]?.batch_ref ?? null;
      setSelectedBatchRef(target);
      if (target) {
        await loadRows(target);
      } else {
        setRows([]);
      }
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setLoading(false);
    }
  }, [loadRows, selectedBatchRef]);

  useEffect(() => {
    void loadBatches();
  }, []);

  const submitCsvBase64 = async (fileName: string, contentBase64: string) => {
    setBusy("import");
    setError(null);
    setNotice(null);
    try {
      const created = await personalFinanceApi.createImport({
        file_name: fileName,
        content_base64: contentBase64,
        provider,
        idempotency_key: newFinanceIdempotencyKey(),
      });
      setNotice(
        created.replayed
          ? `同一ファイル（${created.file_name}）を再表示しました`
          : `${created.file_name} を取り込みました（${created.row_count}行）`,
      );
      setShowPasteBox(false);
      setPasteCsvText("");
      await loadBatches(created.batch_ref);
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handlePickFile = async () => {
    setError(null);
    try {
      const picked = await DocumentPicker.getDocumentAsync({
        type: ["text/csv", "text/comma-separated-values", "text/plain", "*/*"],
        copyToCacheDirectory: true,
      });
      if (picked.canceled || !picked.assets?.[0]) return;
      const asset = picked.assets[0];
      const base64 = await FileSystem.readAsStringAsync(asset.uri, {
        encoding: "base64",
      });
      await submitCsvBase64(asset.name || "statement.csv", base64);
    } catch (err) {
      setError(financeErrorText(err));
    }
  };

  const handleImportPaste = async () => {
    if (!pasteCsvText.trim()) {
      setError("CSVの内容を入力してください");
      return;
    }
    await submitCsvBase64(pasteFileName.trim() || "statement.csv", utf8ToBase64(pasteCsvText));
  };

  const filteredRows = useMemo(
    () => rows.filter((row) => matchesFilter(row, filter)),
    [rows, filter],
  );

  const activeRow = useMemo(
    () => rows.find((r) => r.line_no === activeLineNo) ?? null,
    [rows, activeLineNo],
  );

  const selectedSelections = useMemo(() => {
    const out: { line_no: number; row: Record<string, unknown>; duplicate_confirmed: boolean }[] = [];
    for (const row of rows) {
      if (!checkedLines[row.line_no]) continue;
      if (row.status === "registered" || row.status === "excluded" || row.status === "already_registered") continue;
      const val = drafts[row.line_no] ?? valuesFromRow(row);
      if (!valuesComplete(val)) continue;
      out.push({
        line_no: row.line_no,
        row: selectionRow(val),
        duplicate_confirmed: Boolean(dupConfirmed[row.line_no]),
      });
    }
    return out;
  }, [rows, checkedLines, drafts, dupConfirmed]);

  const handlePreviewRegister = async () => {
    if (!selectedBatchRef || selectedSelections.length === 0) return;
    setBusy("preview-register");
    setError(null);
    try {
      const result = await personalFinanceApi.previewImportRegister(selectedBatchRef, {
        selections: selectedSelections,
      });
      setRegPreview(result);
      setRegConfirmed(false);
      setRegKey(newFinanceIdempotencyKey());
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handleCommitRegister = async () => {
    if (!selectedBatchRef || !regPreview || !regConfirmed || !regKey) return;
    setBusy("register");
    setError(null);
    try {
      const result = await personalFinanceApi.registerImport(selectedBatchRef, {
        selections: selectedSelections,
        confirmation_digest: regPreview.confirmation_digest,
        owner_confirmed: true,
        idempotency_key: regKey,
      });
      setNotice(`${result.results.length}件を台帳へ登録しました`);
      await loadBatches(selectedBatchRef);
      onRegisteredOrChanged();
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handleExclude = async (lineNo: number) => {
    if (!selectedBatchRef) return;
    setBusy(`exclude-${lineNo}`);
    setError(null);
    try {
      await personalFinanceApi.excludeImportRow(selectedBatchRef, lineNo, {
        reason: "重複（同一の取引と判断）",
        idempotency_key: newFinanceIdempotencyKey(),
      });
      setNotice(`行 ${lineNo} を重複として除外しました`);
      await loadBatches(selectedBatchRef);
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handleLoadSource = async (lineNo: number) => {
    if (!selectedBatchRef) return;
    setBusy(`source-${lineNo}`);
    setError(null);
    try {
      const res = await personalFinanceApi.importRowSource(selectedBatchRef, lineNo);
      setSourceText({ lineNo, text: res.text });
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handlePreviewReceipt = async (
    mode: "link" | "unlink",
    lineNo: number,
    candidateRef: string,
  ) => {
    if (!selectedBatchRef) return;
    setBusy(`receipt-${mode}`);
    setError(null);
    try {
      const data = mode === "link"
        ? await personalFinanceApi.previewReceiptLink(selectedBatchRef, lineNo, {
          receipt_candidate_ref: candidateRef,
        })
        : await personalFinanceApi.previewReceiptUnlink(selectedBatchRef, lineNo, {
          receipt_candidate_ref: candidateRef,
        });
      setReceiptPreview({
        mode,
        lineNo,
        candidateRef,
        data,
        key: newFinanceIdempotencyKey(),
      });
      setReceiptConfirmed(false);
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handleCommitReceipt = async () => {
    if (!selectedBatchRef || !receiptPreview || !receiptConfirmed) return;
    setBusy("receipt-commit");
    setError(null);
    try {
      const body = {
        receipt_candidate_ref: receiptPreview.candidateRef,
        confirmed_digest: receiptPreview.data.confirmed_digest,
        owner_confirmed: true as const,
        idempotency_key: receiptPreview.key,
      };
      if (receiptPreview.mode === "link") {
        await personalFinanceApi.linkReceipt(selectedBatchRef, receiptPreview.lineNo, body);
        setNotice(`行 ${receiptPreview.lineNo} にレシートを結び付けました`);
      } else {
        await personalFinanceApi.unlinkReceipt(selectedBatchRef, receiptPreview.lineNo, body);
        setNotice(`行 ${receiptPreview.lineNo} のレシート結び付けを解除しました`);
      }
      setReceiptPreview(null);
      await loadBatches(selectedBatchRef);
      onRegisteredOrChanged();
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const updateRowDraft = (lineNo: number, patch: Partial<RowValues>) => {
    setDrafts((prev) => ({
      ...prev,
      [lineNo]: { ...(prev[lineNo] ?? valuesFromRow(rows.find((r) => r.line_no === lineNo)!)), ...patch },
    }));
    setRegPreview(null);
  };

  return (
    <View testID="finance-import-review-panel">
      {/* CSV 取込セクション */}
      <Surface style={styles.card} elevation={1}>
        <Text variant="titleSmall" style={styles.cardTitle}>
          明細CSVの取込（マネーフォワード ME / Moneytree）
        </Text>
        <SegmentedButtons
          value={provider}
          onValueChange={(v) => setProvider(v as ProviderChoice)}
          density="small"
          style={styles.gapSm}
          buttons={[
            { value: "auto", label: "自動判定" },
            { value: "mf_me_csv", label: "MF ME" },
            { value: "moneytree_csv", label: "Moneytree" },
          ]}
        />
        <View style={styles.rowGap}>
          <Button
            mode="contained"
            icon="file-upload-outline"
            onPress={handlePickFile}
            loading={busy === "import"}
            disabled={busy !== null}
            testID="finance-pick-csv-button"
          >
            CSVを選択
          </Button>
          <Button
            mode="outlined"
            onPress={() => setShowPasteBox((v) => !v)}
            disabled={busy !== null}
            testID="finance-toggle-paste-button"
          >
            {showPasteBox ? "貼付を閉じる" : "CSVを貼り付け"}
          </Button>
        </View>

        {showPasteBox ? (
          <View style={styles.pasteBox}>
            <TextInput
              mode="outlined"
              label="ファイル名"
              value={pasteFileName}
              onChangeText={setPasteFileName}
              dense
              style={styles.input}
            />
            <TextInput
              mode="outlined"
              label="CSVテキスト"
              value={pasteCsvText}
              onChangeText={setPasteCsvText}
              multiline
              numberOfLines={4}
              style={styles.input}
              testID="finance-paste-csv-input"
            />
            <Button
              mode="contained-tonal"
              onPress={handleImportPaste}
              loading={busy === "import"}
              disabled={busy !== null}
              testID="finance-import-paste-submit"
            >
              貼り付けたCSVを取り込む
            </Button>
          </View>
        ) : null}
      </Surface>

      {error ? <Text style={styles.errorBanner}>{error}</Text> : null}
      {notice ? <Text style={styles.noticeBanner}>{notice}</Text> : null}

      {/* バッチ一覧 */}
      {loading ? (
        <ActivityIndicator style={styles.loader} />
      ) : batches.length === 0 ? (
        <Surface style={styles.card} elevation={1}>
          <Text style={styles.muted}>取り込んだ明細ファイルはまだありません。上のボタンからCSVを取り込んでください。</Text>
        </Surface>
      ) : (
        <>
          <View style={styles.chipRow}>
            {batches.map((b) => (
              <Chip
                key={b.batch_ref}
                selected={b.batch_ref === selectedBatchRef}
                onPress={() => {
                  setSelectedBatchRef(b.batch_ref);
                  void loadRows(b.batch_ref);
                }}
                style={styles.chip}
              >
                {b.file_name} ({b.registered_count}/{b.row_count})
              </Chip>
            ))}
          </View>

          {/* フィルタ */}
          <View style={styles.chipRow}>
            {ROW_FILTERS.map((f) => {
              const count = rows.filter((r) => matchesFilter(r, f.id)).length;
              return (
                <Chip
                  key={f.id}
                  selected={filter === f.id}
                  onPress={() => setFilter(f.id)}
                  style={styles.chip}
                  testID={`finance-filter-${f.id}`}
                >
                  {f.label} ({count})
                </Chip>
              );
            })}
          </View>

          {/* 行一覧 */}
          {filteredRows.length === 0 ? (
            <Surface style={styles.card} elevation={1}>
              <Text style={styles.muted}>この絞り込みに該当する行はありません。</Text>
            </Surface>
          ) : (
            filteredRows.map((row) => {
              const draft = drafts[row.line_no] ?? valuesFromRow(row);
              const isDone = row.status === "registered" || row.status === "excluded" || row.status === "already_registered";
              const isDup = hasDuplicateSuspicion(row);
              const isExpanded = activeLineNo === row.line_no;
              const candidates = row.match?.candidates ?? [];
              const receiptCandidates = candidates.filter((c) => c.kind === "receipt" && c.receipt_candidate_ref);

              return (
                <Surface
                  key={row.line_no}
                  style={[styles.rowCard, isDup && styles.rowCardWarn]}
                  elevation={1}
                  testID={`finance-import-row-${row.line_no}`}
                >
                  <Pressable onPress={() => setActiveLineNo(isExpanded ? null : row.line_no)}>
                    <View style={styles.rowHeader}>
                      <View style={styles.rowHeaderLeft}>
                        {!isDone ? (
                          <Checkbox
                            status={checkedLines[row.line_no] ? "checked" : "unchecked"}
                            onPress={() => {
                              setCheckedLines((prev) => ({ ...prev, [row.line_no]: !prev[row.line_no] }));
                              setRegPreview(null);
                            }}
                          />
                        ) : null}
                        <View style={styles.flex1}>
                          <Text style={styles.rowTitle}>
                            L{row.line_no}: {draft.description || "（内容なし）"}
                          </Text>
                          <Text style={styles.rowSub}>
                            {draft.occurred_on || "日付未定"} / {draft.account_alias || "口座未定"} / {rowStatusLabel(row.status)}
                          </Text>
                        </View>
                      </View>
                      <Text style={styles.rowAmount}>{formatSigned(row)}</Text>
                    </View>
                  </Pressable>

                  {/* 確認理由 */}
                  {row.review_reasons.length > 0 ? (
                    <Text style={styles.warnText}>
                      確認理由: {row.review_reasons.map(reviewReasonLabel).join(" / ")}
                    </Text>
                  ) : null}

                  {/* 重複・照合候補 */}
                  {candidates.length > 0 ? (
                    <View style={styles.candidateBox}>
                      <Text style={styles.candidateHeading}>重複・照合候補 ({candidates.length}件)</Text>
                      {candidates.map((cand: FinanceImportCandidate, idx: number) => (
                        <View key={`${cand.row_ref ?? cand.receipt_candidate_ref ?? cand.batch_ref ?? idx}-${idx}`} style={styles.candidateItem}>
                          <Text style={styles.candidateTitle}>
                            [{candidateKindLabel(cand.kind)} / {confidenceLabel(cand.confidence)}]{" "}
                            {cand.occurred_on || "—"} {cand.description ?? ""}
                          </Text>
                          <Text style={styles.candidateMeta}>
                            理由: {cand.reasons.map(matchReasonLabel).join("・")}
                            {typeof cand.amount_minor === "number"
                              ? ` / ${formatMinor(cand.amount_minor, cand.currency || "JPY")}`
                              : ""}
                          </Text>
                        </View>
                      ))}
                    </View>
                  ) : null}

                  {/* 重複疑い時の即時判断 */}
                  {isDup && !isDone ? (
                    <View style={styles.dupActions}>
                      <View style={styles.checkboxRow}>
                        <Checkbox
                          status={dupConfirmed[row.line_no] ? "checked" : "unchecked"}
                          onPress={() => {
                            setDupConfirmed((prev) => ({ ...prev, [row.line_no]: !prev[row.line_no] }));
                            setRegPreview(null);
                          }}
                        />
                        <Text
                          style={styles.checkboxLabel}
                          onPress={() => {
                            setDupConfirmed((prev) => ({ ...prev, [row.line_no]: !prev[row.line_no] }));
                            setRegPreview(null);
                          }}
                        >
                          別物として登録する（重複ではない）
                        </Text>
                      </View>
                      <Button
                        compact
                        mode="outlined"
                        textColor="#f38ba8"
                        onPress={() => handleExclude(row.line_no)}
                        loading={busy === `exclude-${row.line_no}`}
                        disabled={busy !== null}
                        testID={`finance-exclude-row-${row.line_no}`}
                      >
                        重複として除外
                      </Button>
                    </View>
                  ) : null}

                  {/* 登録済み行へのレシート結び付け／解除 */}
                  {row.status === "registered" && receiptCandidates.length > 0 ? (
                    <View style={styles.receiptActionRow}>
                      {receiptCandidates.map((cand) => {
                        const ref = cand.receipt_candidate_ref!;
                        return (
                          <View key={ref} style={styles.rowGap}>
                            <Button
                              compact
                              mode="contained-tonal"
                              onPress={() => handlePreviewReceipt("link", row.line_no, ref)}
                              disabled={busy !== null}
                              testID={`finance-receipt-link-${row.line_no}`}
                            >
                              レシートを結び付け
                            </Button>
                            <Button
                              compact
                              mode="outlined"
                              onPress={() => handlePreviewReceipt("unlink", row.line_no, ref)}
                              disabled={busy !== null}
                              testID={`finance-receipt-unlink-${row.line_no}`}
                            >
                              結び付け解除
                            </Button>
                          </View>
                        );
                      })}
                    </View>
                  ) : null}

                  {/* 展開時の詳細編集・原本確認 */}
                  {isExpanded ? (
                    <View style={styles.detailBox}>
                      <Divider style={styles.divider} />
                      <Button
                        compact
                        mode="text"
                        onPress={() => handleLoadSource(row.line_no)}
                        loading={busy === `source-${row.line_no}`}
                      >
                        元のCSV行を表示
                      </Button>
                      {sourceText?.lineNo === row.line_no ? (
                        <Text style={styles.monoBox}>{sourceText.text}</Text>
                      ) : null}
                      {!isDone ? (
                        <>
                          <SegmentedButtons
                            value={draft.kind || "expense"}
                            onValueChange={(v) =>
                              updateRowDraft(row.line_no, { kind: v === "income" ? "income" : "expense" })
                            }
                            density="small"
                            style={styles.gapSm}
                            buttons={[
                              { value: "expense", label: "支出" },
                              { value: "income", label: "収入" },
                            ]}
                          />
                          <TextInput
                            mode="outlined"
                            dense
                            label="日付 (YYYY-MM-DD)"
                            value={draft.occurred_on}
                            onChangeText={(t) => updateRowDraft(row.line_no, { occurred_on: t })}
                            style={styles.input}
                          />
                          <TextInput
                            mode="outlined"
                            dense
                            label="口座"
                            value={draft.account_alias}
                            onChangeText={(t) => updateRowDraft(row.line_no, { account_alias: t })}
                            style={styles.input}
                          />
                          <TextInput
                            mode="outlined"
                            dense
                            label="分類"
                            value={draft.category ?? ""}
                            onChangeText={(t) => updateRowDraft(row.line_no, { category: t })}
                            style={styles.input}
                          />
                          <TextInput
                            mode="outlined"
                            dense
                            label="内容"
                            value={draft.description ?? ""}
                            onChangeText={(t) => updateRowDraft(row.line_no, { description: t })}
                            style={styles.input}
                          />
                        </>
                      ) : null}
                    </View>
                  ) : null}
                </Surface>
              );
            })
          )}

          {/* レシート結び付け／解除の本人確認パネル */}
          {receiptPreview ? (
            <Surface style={styles.confirmCard} elevation={2} testID="finance-receipt-confirm-panel">
              <Text style={styles.confirmTitle}>
                {receiptPreview.mode === "link" ? "レシート結び付けの最終確認" : "レシート解除の最終確認"}
              </Text>
              <Text style={styles.confirmMeta}>
                行 L{receiptPreview.lineNo} / 金額影響なし（追加出典のみ更新）
              </Text>
              <View style={styles.checkboxRow}>
                <Checkbox
                  status={receiptConfirmed ? "checked" : "unchecked"}
                  onPress={() => setReceiptConfirmed((v) => !v)}
                />
                <Text style={styles.checkboxLabel} onPress={() => setReceiptConfirmed((v) => !v)}>
                  本人の確認として確定します
                </Text>
              </View>
              <View style={styles.rowGap}>
                <Button
                  mode="contained"
                  disabled={!receiptConfirmed || busy !== null}
                  loading={busy === "receipt-commit"}
                  onPress={handleCommitReceipt}
                  testID="finance-receipt-commit-button"
                >
                  確定する
                </Button>
                <Button mode="text" onPress={() => setReceiptPreview(null)} disabled={busy !== null}>
                  キャンセル
                </Button>
              </View>
            </Surface>
          ) : null}

          {/* 登録プレビュー・確定パネル */}
          <Surface style={styles.confirmCard} elevation={2}>
            <Text style={styles.confirmTitle}>
              選択中の登録対象: {selectedSelections.length}件
            </Text>
            {!regPreview ? (
              <Button
                mode="contained"
                disabled={selectedSelections.length === 0 || busy !== null}
                loading={busy === "preview-register"}
                onPress={handlePreviewRegister}
                style={styles.gapSm}
                testID="finance-register-preview-button"
              >
                選択した行の登録内容を確認
              </Button>
            ) : (
              <View testID="finance-register-confirm-box">
                <Text style={styles.confirmMeta}>
                  確認済み件数: {regPreview.rows.length}件（確認ダイジェスト取得済み）
                </Text>
                <View style={styles.checkboxRow}>
                  <Checkbox
                    status={regConfirmed ? "checked" : "unchecked"}
                    onPress={() => setRegConfirmed((v) => !v)}
                  />
                  <Text style={styles.checkboxLabel} onPress={() => setRegConfirmed((v) => !v)}>
                    内容を確認し、本人の台帳へ登録します
                  </Text>
                </View>
                <View style={styles.rowGap}>
                  <Button
                    mode="contained"
                    disabled={!regConfirmed || busy !== null}
                    loading={busy === "register"}
                    onPress={handleCommitRegister}
                    testID="finance-register-commit-button"
                  >
                    台帳へ登録する
                  </Button>
                  <Button mode="text" onPress={() => setRegPreview(null)} disabled={busy !== null}>
                    戻る
                  </Button>
                </View>
              </View>
            )}
          </Surface>
        </>
      )}
      {activeRow ? null : null}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: "#1e1e2e",
    borderRadius: 12,
    padding: 12,
    marginBottom: 12,
  },
  cardTitle: { color: "#cdd6f4", fontWeight: "700", marginBottom: 8 },
  gapSm: { marginVertical: 6 },
  rowGap: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 6 },
  pasteBox: { marginTop: 10 },
  input: { marginBottom: 6, backgroundColor: "#181825" },
  errorBanner: {
    color: "#f38ba8",
    backgroundColor: "#311b27",
    padding: 10,
    borderRadius: 8,
    marginBottom: 10,
    fontSize: 13,
  },
  noticeBanner: {
    color: "#a6e3a1",
    backgroundColor: "#1b2e23",
    padding: 10,
    borderRadius: 8,
    marginBottom: 10,
    fontSize: 13,
  },
  loader: { marginVertical: 24 },
  muted: { color: "#a6adc8", fontSize: 13 },
  chipRow: { flexDirection: "row", flexWrap: "wrap", gap: 6, marginBottom: 10 },
  chip: { backgroundColor: "#313244" },
  rowCard: {
    backgroundColor: "#1e1e2e",
    borderRadius: 10,
    padding: 10,
    marginBottom: 8,
  },
  rowCardWarn: {
    borderWidth: 1,
    borderColor: "#fab387",
  },
  rowHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  rowHeaderLeft: { flexDirection: "row", alignItems: "center", flex: 1, marginRight: 8 },
  flex1: { flex: 1 },
  rowTitle: { color: "#cdd6f4", fontSize: 14, fontWeight: "600" },
  rowSub: { color: "#a6adc8", fontSize: 12, marginTop: 2 },
  rowAmount: { color: "#cdd6f4", fontSize: 14, fontWeight: "700" },
  warnText: { color: "#fab387", fontSize: 12, marginTop: 4 },
  candidateBox: {
    marginTop: 8,
    backgroundColor: "#181825",
    borderRadius: 8,
    padding: 8,
  },
  candidateHeading: { color: "#f9e2af", fontSize: 12, fontWeight: "600", marginBottom: 4 },
  candidateItem: { marginTop: 4 },
  candidateTitle: { color: "#cdd6f4", fontSize: 12 },
  candidateMeta: { color: "#a6adc8", fontSize: 11 },
  dupActions: { marginTop: 8, gap: 6 },
  receiptActionRow: { marginTop: 8 },
  detailBox: { marginTop: 8 },
  divider: { marginBottom: 8, backgroundColor: "#313244" },
  monoBox: {
    backgroundColor: "#11111b",
    color: "#cdd6f4",
    fontSize: 11,
    padding: 8,
    borderRadius: 6,
    marginVertical: 6,
  },
  confirmCard: {
    backgroundColor: "#181825",
    borderRadius: 12,
    padding: 12,
    marginTop: 6,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: "#45475a",
  },
  confirmTitle: { color: "#cdd6f4", fontSize: 14, fontWeight: "700" },
  confirmMeta: { color: "#a6adc8", fontSize: 12, marginTop: 4 },
  checkboxRow: { flexDirection: "row", alignItems: "center", marginTop: 6 },
  checkboxLabel: { color: "#cdd6f4", fontSize: 12, flex: 1 },
});
