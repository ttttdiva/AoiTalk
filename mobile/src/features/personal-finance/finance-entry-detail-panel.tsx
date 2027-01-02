import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import {
  ActivityIndicator,
  Button,
  Checkbox,
  Divider,
  SegmentedButtons,
  Surface,
  Text,
  TextInput,
} from "react-native-paper";
import {
  newFinanceIdempotencyKey,
  personalFinanceApi,
  type FinanceEntry,
  type FinanceEntryCorrectionPreview,
  type FinanceEntryCorrectionValues,
  type FinanceEntrySource,
} from "../../lib/personal-finance-api";
import { financeErrorText, formatMinor, sourceKindLabel } from "./finance-import-labels";

type Draft = {
  occurred_on: string;
  kind: "income" | "expense";
  amount_minor: string;
  account_alias: string;
  category: string;
  description: string;
  memo: string;
};

const FIELD_LABELS: Record<string, string> = {
  occurred_on: "日付",
  kind: "区分",
  amount_minor: "金額",
  currency: "通貨",
  account_alias: "口座",
  category: "分類",
  description: "内容",
  memo: "メモ",
};

function draftOf(entry: FinanceEntry): Draft {
  return {
    occurred_on: entry.occurred_on,
    kind: entry.kind === "income" ? "income" : "expense",
    amount_minor: String(entry.amount_minor),
    account_alias: entry.account_alias,
    category: entry.category ?? "",
    description: entry.description ?? "",
    memo: entry.memo ?? "",
  };
}

function patchOf(entry: FinanceEntry, draft: Draft): FinanceEntryCorrectionValues {
  const patch: FinanceEntryCorrectionValues = {};
  const amount = Number.parseInt(draft.amount_minor.trim(), 10);
  if (draft.occurred_on.trim() !== entry.occurred_on) patch.occurred_on = draft.occurred_on.trim();
  if (draft.kind !== entry.kind) patch.kind = draft.kind;
  if (Number.isSafeInteger(amount) && amount !== entry.amount_minor) patch.amount_minor = amount;
  if (draft.account_alias.trim() !== entry.account_alias) patch.account_alias = draft.account_alias.trim();
  if (draft.category.trim() !== (entry.category ?? "")) patch.category = draft.category.trim() || null;
  if (draft.description.trim() !== (entry.description ?? "")) patch.description = draft.description.trim() || null;
  if (draft.memo.trim() !== (entry.memo ?? "")) patch.memo = draft.memo.trim() || null;
  return patch;
}

function validPatch(patch: FinanceEntryCorrectionValues, draft: Draft): boolean {
  if (Object.keys(patch).length === 0) return false;
  const amount = Number.parseInt(draft.amount_minor.trim(), 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(draft.occurred_on.trim())
    && Number.isSafeInteger(amount) && amount > 0
    && draft.account_alias.trim().length > 0 && draft.account_alias.trim().length <= 64;
}

type Props = {
  entry: FinanceEntry;
  onCorrected: (newRowRef: string) => void;
  onClose: () => void;
};

export function FinanceEntryDetailPanel({ entry, onCorrected, onClose }: Props) {
  const [sources, setSources] = useState<FinanceEntrySource[] | null>(null);
  const [sourceError, setSourceError] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft>(() => draftOf(entry));
  const [preview, setPreview] = useState<FinanceEntryCorrectionPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [idempotencyKey, setIdempotencyKey] = useState<string | null>(null);
  const [busy, setBusy] = useState<"preview" | "commit" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setDraft(draftOf(entry));
    setPreview(null);
    setConfirmed(false);
    setIdempotencyKey(null);
    setError(null);
    setSources(null);
    setSourceError(null);
    void personalFinanceApi.entrySources(entry.row_ref)
      .then((res) => {
        if (active) setSources(res.sources);
      })
      .catch((err) => {
        if (active) setSourceError(financeErrorText(err));
      });
    return () => {
      active = false;
    };
  }, [entry]);

  const patch = patchOf(entry, draft);
  const canPreview = validPatch(patch, draft) && busy === null;

  const updateDraft = (next: Partial<Draft>) => {
    setDraft((prev) => ({ ...prev, ...next }));
    setPreview(null);
    setConfirmed(false);
    setIdempotencyKey(null);
    setError(null);
  };

  const handlePreview = async () => {
    if (!canPreview) return;
    setBusy("preview");
    setError(null);
    try {
      const result = await personalFinanceApi.previewCorrection(entry.row_ref, patch);
      setPreview(result);
      setConfirmed(false);
      setIdempotencyKey(newFinanceIdempotencyKey());
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  const handleCommit = async () => {
    if (!preview || !confirmed || !idempotencyKey) return;
    setBusy("commit");
    setError(null);
    try {
      const result = await personalFinanceApi.correctEntry(entry.row_ref, {
        row: patch,
        confirmed_digest: preview.confirmed_digest,
        owner_confirmed: true,
        idempotency_key: idempotencyKey,
      });
      onCorrected(result.row_ref);
    } catch (err) {
      setError(financeErrorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Surface style={styles.card} elevation={2} testID="finance-entry-detail-panel">
      <View style={styles.header}>
        <Text variant="titleMedium" style={styles.title}>
          明細の出典・訂正
        </Text>
        <Button compact onPress={onClose} textColor="#a6adc8">
          閉じる
        </Button>
      </View>

      <Text style={styles.sectionLabel}>出典の履歴</Text>
      {sources === null && !sourceError ? (
        <ActivityIndicator size="small" />
      ) : sourceError ? (
        <Text style={styles.errorText}>{sourceError}</Text>
      ) : sources && sources.length === 0 ? (
        <Text style={styles.muted}>手入力の明細（添付出典なし）</Text>
      ) : (
        <View style={styles.sourceList}>
          {(sources ?? []).map((src, idx) => (
            <View key={`${src.source_ref}-${idx}`} style={styles.sourceItem}>
              <Text style={styles.sourceTitle}>
                {sourceKindLabel(src.kind)} {src.current ? "（有効）" : "（履歴）"}
              </Text>
              <Text style={styles.sourceMeta}>
                SHA: {src.source_sha256.slice(0, 12)}… / {src.mime_type}
              </Text>
            </View>
          ))}
        </View>
      )}

      <Divider style={styles.divider} />
      <Text style={styles.sectionLabel}>内容を訂正（新しい確定行を追記）</Text>

      <SegmentedButtons
        value={draft.kind}
        onValueChange={(value) => updateDraft({ kind: value === "income" ? "income" : "expense" })}
        density="small"
        style={styles.fieldGap}
        buttons={[
          { value: "expense", label: "支出" },
          { value: "income", label: "収入" },
        ]}
      />

      <TextInput
        mode="outlined"
        label="日付 (YYYY-MM-DD)"
        value={draft.occurred_on}
        onChangeText={(text) => updateDraft({ occurred_on: text })}
        style={styles.input}
        dense
      />
      <TextInput
        mode="outlined"
        label="金額（円）"
        keyboardType="number-pad"
        value={draft.amount_minor}
        onChangeText={(text) => updateDraft({ amount_minor: text.replace(/[^\d]/g, "") })}
        style={styles.input}
        dense
      />
      <TextInput
        mode="outlined"
        label="口座名"
        value={draft.account_alias}
        onChangeText={(text) => updateDraft({ account_alias: text })}
        style={styles.input}
        dense
      />
      <TextInput
        mode="outlined"
        label="分類"
        value={draft.category}
        onChangeText={(text) => updateDraft({ category: text })}
        style={styles.input}
        dense
      />
      <TextInput
        mode="outlined"
        label="内容"
        value={draft.description}
        onChangeText={(text) => updateDraft({ description: text })}
        style={styles.input}
        dense
      />
      <TextInput
        mode="outlined"
        label="メモ"
        value={draft.memo}
        onChangeText={(text) => updateDraft({ memo: text })}
        style={styles.input}
        dense
      />

      {error ? <Text style={styles.errorText}>{error}</Text> : null}

      {!preview ? (
        <Button
          mode="contained-tonal"
          disabled={!canPreview}
          loading={busy === "preview"}
          onPress={handlePreview}
          style={styles.actionButton}
          testID="finance-correction-preview-button"
        >
          訂正内容を確認
        </Button>
      ) : (
        <View style={styles.previewBox} testID="finance-correction-confirm-box">
          <Text style={styles.previewTitle}>
            変更項目: {preview.changed_fields.map((f) => FIELD_LABELS[f] ?? f).join("・")}
          </Text>
          <Text style={styles.previewDetail}>
            訂正後: {String(preview.row.occurred_on ?? "")} / {preview.row.kind === "income" ? "収入" : "支出"} /{" "}
            {formatMinor(Number(preview.row.amount_minor ?? 0), String(preview.row.currency ?? "JPY"))} /{" "}
            {String(preview.row.account_alias ?? "")}
          </Text>
          <View style={styles.checkboxRow}>
            <Checkbox
              status={confirmed ? "checked" : "unchecked"}
              onPress={() => setConfirmed((prev) => !prev)}
            />
            <Text style={styles.checkboxLabel} onPress={() => setConfirmed((prev) => !prev)}>
              この内容で訂正行を追記します（元の行は履歴として残ります）
            </Text>
          </View>
          <View style={styles.previewActions}>
            <Button
              mode="contained"
              disabled={!confirmed || busy !== null}
              loading={busy === "commit"}
              onPress={handleCommit}
              testID="finance-correction-commit-button"
            >
              訂正を確定
            </Button>
            <Button mode="text" onPress={() => setPreview(null)} disabled={busy !== null}>
              戻る
            </Button>
          </View>
        </View>
      )}
    </Surface>
  );
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: "#1e1e2e",
    borderRadius: 12,
    padding: 14,
    marginBottom: 14,
  },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 8,
  },
  title: { color: "#cdd6f4", fontWeight: "700" },
  sectionLabel: { color: "#bac2de", fontSize: 13, fontWeight: "600", marginBottom: 6 },
  muted: { color: "#a6adc8", fontSize: 12 },
  sourceList: { gap: 6 },
  sourceItem: {
    backgroundColor: "#181825",
    borderRadius: 8,
    padding: 8,
  },
  sourceTitle: { color: "#cdd6f4", fontSize: 13, fontWeight: "600" },
  sourceMeta: { color: "#a6adc8", fontSize: 11, marginTop: 2 },
  divider: { marginVertical: 12, backgroundColor: "#313244" },
  fieldGap: { marginBottom: 8 },
  input: { marginBottom: 6, backgroundColor: "#181825" },
  actionButton: { marginTop: 8 },
  errorText: { color: "#f38ba8", fontSize: 12, marginTop: 6 },
  previewBox: {
    marginTop: 10,
    backgroundColor: "#181825",
    borderRadius: 8,
    padding: 10,
    borderWidth: 1,
    borderColor: "#45475a",
  },
  previewTitle: { color: "#f9e2af", fontSize: 13, fontWeight: "600" },
  previewDetail: { color: "#cdd6f4", fontSize: 12, marginTop: 4 },
  checkboxRow: { flexDirection: "row", alignItems: "center", marginTop: 8 },
  checkboxLabel: { color: "#cdd6f4", fontSize: 12, flex: 1 },
  previewActions: { flexDirection: "row", gap: 8, marginTop: 8 },
});
