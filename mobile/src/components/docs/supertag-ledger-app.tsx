import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Alert, Modal, Pressable, ScrollView, StyleSheet, View } from "react-native";
import {
  ActivityIndicator,
  Button,
  Chip,
  Icon,
  IconButton,
  Searchbar,
  SegmentedButtons,
  Text,
  TextInput,
  useTheme,
} from "react-native-paper";
import {
  ACCENT_PRESETS,
  BUDGET_CATEGORIES,
  LEDGER_CATEGORIES,
  PAYMENT_METHODS,
  buildLocalLedgerSummary,
  createLocalLedgerEntry,
  currentMonthLocal,
  deleteLocalLedgerEntry,
  formatMonthLabel,
  formatYen,
  loadLocalLedgerData,
  shiftMonthStr,
  todayDateLocal,
  updateLocalLedgerEntry,
  upsertLocalLedgerBudget,
  type LocalLedgerBudget,
  type LocalLedgerEntry,
} from "../../lib/ledger-local";
import { useNetworkStore } from "../../stores/network";
import { useSyncStatusStore } from "../../stores/sync-status";
import * as DocumentPicker from "expo-document-picker";
import { captureLedgerScope, saveLedgerAccent, uploadLedgerReceipt } from "../../lib/ledger-remote";
import { DocsAttachments } from "./docs-cards";

type LedgerTab = "summary" | "calendar" | "entries" | "budgets";

const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];

export function SupertagLedgerApp({ onOpenNode }: { onOpenNode: (nodeId: string) => void }) {
  const { colors } = useTheme();
  const online = Boolean(useNetworkStore((state) => state.connected ?? state.online));

  const syncFinished = useSyncStatusStore((state) => state.lastFinishedAt);
  const [receiptNode, setReceiptNode] = useState<string | null>(null);
  const [receiptRevision, setReceiptRevision] = useState(0);
  const [receiptBusy, setReceiptBusy] = useState(false);
  const [accentBusy, setAccentBusy] = useState(false);
  const [month, setMonth] = useState(currentMonthLocal);
  const [tab, setTab] = useState<LedgerTab>("summary");
  const [entries, setEntries] = useState<LocalLedgerEntry[]>([]);
  const [budgets, setBudgets] = useState<LocalLedgerBudget[]>([]);
  const [accentColor, setAccentColor] = useState("#10b981");
  const [schemaReady, setSchemaReady] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [showThemePicker, setShowThemePicker] = useState(false);

  // Calendar
  const [selectedDate, setSelectedDate] = useState<string | null>(null);

  // Entries filters
  const [query, setQuery] = useState("");
  const [kindFilter, setKindFilter] = useState<"" | "支出" | "収入">("");
  const [categoryFilter, setCategoryFilter] = useState("");

  // Form modal
  const [formVisible, setFormVisible] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [formTitle, setFormTitle] = useState("");
  const [formAmount, setFormAmount] = useState("");
  const [formDate, setFormDate] = useState(todayDateLocal);
  const [formKind, setFormKind] = useState<"支出" | "収入">("支出");
  const [formCategory, setFormCategory] = useState<string>("食費");
  const [formMerchant, setFormMerchant] = useState("");
  const [formPayment, setFormPayment] = useState("");
  const [formMemo, setFormMemo] = useState("");
  const [saving, setSaving] = useState(false);

  // Budget form
  const [budgetCat, setBudgetCat] = useState<string>("全体");
  const [budgetAmount, setBudgetAmount] = useState("");
  const [budgetScope, setBudgetScope] = useState<"month" | "default">("month");
  const [savingBudget, setSavingBudget] = useState(false);

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await loadLocalLedgerData();
      setEntries(data.entries);
      setBudgets(data.budgets);
      setAccentColor(data.accentColor);
      setSchemaReady(data.schemaReady);
    } catch (err) {
      setError(err instanceof Error ? err.message : "家計簿データの読み込みに失敗しました");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, syncFinished]);

  const changeAccent = async (hex: string) => {
    if (!online || accentBusy) return;
    setAccentBusy(true);
    try {
      const scope = await captureLedgerScope();
      setAccentColor(await saveLedgerAccent(scope, hex));
    } catch (err) {
      Alert.alert("色の保存に失敗しました", err instanceof Error ? err.message : "再試行してください");
    } finally {
      setAccentBusy(false);
    }
  };

  const addReceipt = async () => {
    if (!receiptNode || !online || receiptBusy) return;
    setReceiptBusy(true);
    try {
      const scope = await captureLedgerScope();
      const picked = await DocumentPicker.getDocumentAsync({ type: "image/*", multiple: false, copyToCacheDirectory: true });
      if (!picked.canceled && picked.assets[0]) {
        await uploadLedgerReceipt(scope, receiptNode, picked.assets[0]);
        setReceiptRevision((v) => v + 1);
      }
    } catch (err) {
      Alert.alert("レシートの保存に失敗しました", err instanceof Error ? err.message : "再試行してください");
    } finally {
      setReceiptBusy(false);
    }
  };

  const summary = useMemo(
    () => buildLocalLedgerSummary(month, entries, budgets, accentColor, schemaReady),
    [month, entries, budgets, accentColor, schemaReady],
  );

  const monthEntries = useMemo(
    () => entries.filter((e) => e.date.startsWith(month)),
    [entries, month],
  );

  const filteredEntries = useMemo(() => {
    const q = query.trim().toLowerCase();
    return monthEntries.filter((e) => {
      if (kindFilter && e.kind !== kindFilter) return false;
      if (categoryFilter && e.category !== categoryFilter) return false;
      if (q) {
        const hay = `${e.title} ${e.category} ${e.merchant} ${e.payment_method} ${e.memo}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [monthEntries, kindFilter, categoryFilter, query]);

  const selectedDayEntries = useMemo(
    () => (selectedDate ? monthEntries.filter((e) => e.date === selectedDate) : []),
    [monthEntries, selectedDate],
  );

  const openCreate = (presetDate?: string) => {
    setEditingId(null);
    setFormTitle("");
    setFormAmount("");
    setFormDate(presetDate || todayDateLocal());
    setFormKind("支出");
    setFormCategory("食費");
    setFormMerchant("");
    setFormPayment("");
    setFormMemo("");
    setFormVisible(true);
  };

  const openEdit = (entry: LocalLedgerEntry) => {
    setEditingId(entry.id);
    setFormTitle(entry.title);
    setFormAmount(String(entry.amount));
    setFormDate(entry.date);
    setFormKind(entry.kind);
    setFormCategory(entry.category);
    setFormMerchant(entry.merchant);
    setFormPayment(entry.payment_method);
    setFormMemo(entry.memo);
    setFormVisible(true);
  };

  const handleSaveEntry = async () => {
    if (saving) return;
    const parsedAmount = Number(formAmount.replace(/[,¥￥円\s]/g, ""));
    if (!formTitle.trim()) {
      Alert.alert("入力エラー", "取引内容を入力してください");
      return;
    }
    if (!Number.isSafeInteger(parsedAmount) || parsedAmount <= 0) {
      Alert.alert("入力エラー", "金額は1円以上の整数で入力してください");
      return;
    }
    setSaving(true);
    try {
      if (editingId) {
        await updateLocalLedgerEntry(editingId, {
          title: formTitle.trim(),
          amount: parsedAmount,
          date: formDate.trim() || todayDateLocal(),
          kind: formKind,
          category: formCategory,
          merchant: formMerchant.trim(),
          payment_method: formPayment,
          memo: formMemo.trim(),
        });
      } else {
        await createLocalLedgerEntry({
          title: formTitle.trim(),
          amount: parsedAmount,
          date: formDate.trim() || todayDateLocal(),
          kind: formKind,
          category: formCategory,
          merchant: formMerchant.trim(),
          payment_method: formPayment,
          memo: formMemo.trim(),
        });
      }
      setFormVisible(false);
      await reload();
    } catch (err) {
      Alert.alert("保存エラー", err instanceof Error ? err.message : "保存に失敗しました");
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = (entry: LocalLedgerEntry) => {
    Alert.alert("取引を削除", `「${entry.title}」（${formatYen(entry.amount)}）を削除しますか？`, [
      { text: "キャンセル", style: "cancel" },
      {
        text: "削除",
        style: "destructive",
        onPress: () => {
          void deleteLocalLedgerEntry(entry.id).then(reload);
        },
      },
    ]);
  };

  const handleSaveBudget = async () => {
    if (savingBudget) return;
    const parsed = Number(budgetAmount.replace(/[,¥￥円\s]/g, ""));
    if (!Number.isInteger(parsed) || parsed < 0) {
      Alert.alert("入力エラー", "予算額は0以上の整数で入力してください");
      return;
    }
    setSavingBudget(true);
    try {
      await upsertLocalLedgerBudget({
        category: budgetCat,
        amount: parsed,
        month: budgetScope === "default" ? "default" : month,
      });
      setBudgetAmount("");
      await reload();
    } catch (err) {
      Alert.alert("保存エラー", err instanceof Error ? err.message : "予算の保存に失敗しました");
    } finally {
      setSavingBudget(false);
    }
  };

  const maxTrendValue = useMemo(
    () => Math.max(1, ...summary.monthly_trend.flatMap((t) => [t.expense, t.income])),
    [summary.monthly_trend],
  );

  const firstWeekday = useMemo(() => {
    const [y, m] = month.split("-").map(Number);
    return new Date(y, m - 1, 1).getDay();
  }, [month]);

  const renderEntryCard = (entry: LocalLedgerEntry) => {
    const isIncome = entry.kind === "収入";
    return (
      <View
        key={entry.id}
        style={[styles.entryCard, { backgroundColor: colors.surface, borderColor: colors.outlineVariant }]}
      >
        <View style={{ flex: 1, gap: 2 }}>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <Text variant="titleSmall" numberOfLines={1}>{entry.title}</Text>
            <Chip compact textStyle={{ fontSize: 11 }}>{entry.category}</Chip>
          </View>
          <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>
            {entry.date}
            {entry.merchant ? ` ・ ${entry.merchant}` : ""}
            {entry.payment_method ? ` ・ ${entry.payment_method}` : ""}
          </Text>
          {entry.memo ? (
            <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }} numberOfLines={2}>
              {entry.memo}
            </Text>
          ) : null}
        </View>
        <View style={{ alignItems: "flex-end", gap: 2 }}>
          <Text
            variant="titleSmall"
            style={{
              fontWeight: "700",
              color: isIncome ? "#10b981" : colors.onSurface,
            }}
          >
            {isIncome ? `+${formatYen(entry.amount)}` : formatYen(entry.amount)}
          </Text>
          <View style={{ flexDirection: "row" }}>
            <IconButton icon="pencil-outline" size={16} onPress={() => openEdit(entry)} accessibilityLabel="編集" />
            <IconButton icon="trash-can-outline" size={16} onPress={() => handleDelete(entry)} accessibilityLabel="削除" />
            <IconButton icon="receipt-text-outline" size={16} onPress={() => setReceiptNode(entry.id)} accessibilityLabel="レシート" />
            <IconButton icon="open-in-new" size={16} onPress={() => onOpenNode(entry.id)} accessibilityLabel="Docsを開く" />
          </View>
        </View>
      </View>
    );
  };

  return (
    <View style={{ gap: 12 }}>
      {receiptNode ? (
        <Modal visible onRequestClose={() => setReceiptNode(null)} animationType="slide">
          <ScrollView contentContainerStyle={{ padding: 16, gap: 12, backgroundColor: colors.background, flexGrow: 1 }}>
            <Text variant="titleLarge">レシート</Text>
            {online ? <DocsAttachments nodeId={receiptNode} reloadToken={receiptRevision} /> : <Text>添付の表示・追加にはサーバー接続が必要です。</Text>}
            <Button mode="contained" disabled={!online || receiptBusy} loading={receiptBusy} onPress={() => void addReceipt()}>画像を追加</Button>
            <Button onPress={() => setReceiptNode(null)}>閉じる</Button>
          </ScrollView>
        </Modal>
      ) : null}
      {/* Header Bar */}
      <View
        style={[
          styles.headerCard,
          { backgroundColor: colors.surface, borderColor: colors.outlineVariant, borderTopColor: accentColor },
        ]}
      >
        <View style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between" }}>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 4 }}>
            <IconButton
              icon="chevron-left"
              size={20}
              onPress={() => {
                setMonth((m) => shiftMonthStr(m, -1));
                setSelectedDate(null);
              }}
              accessibilityLabel="前月"
            />
            <Text variant="titleMedium" style={{ fontWeight: "700" }}>{formatMonthLabel(month)}</Text>
            <IconButton
              icon="chevron-right"
              size={20}
              onPress={() => {
                setMonth((m) => shiftMonthStr(m, 1));
                setSelectedDate(null);
              }}
              accessibilityLabel="翌月"
            />
          </View>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 4 }}>
            {!online ? (
              <Chip compact icon="cloud-off-outline" textStyle={{ fontSize: 10 }}>オフライン</Chip>
            ) : null}
            <IconButton
              icon="palette-outline"
              size={20}
              onPress={() => setShowThemePicker((v) => !v)}
              accessibilityLabel="テーマカラー"
            />
            <Button
              mode="contained"
              compact
              buttonColor={accentColor}
              textColor="#ffffff"
              icon="plus"
              onPress={() => openCreate()}
            >
              記録
            </Button>
          </View>
        </View>

        {showThemePicker ? (
          <View style={{ flexDirection: "row", gap: 10, paddingTop: 8, justifyContent: "flex-end" }}>
            {ACCENT_PRESETS.map((p) => (
              <Pressable
                key={p.id}
                onPress={() => void changeAccent(p.hex)}
                disabled={!online || accentBusy}
                accessibilityLabel={`テーマカラー ${p.label}`}
                style={{
                  width: 22,
                  height: 22,
                  borderRadius: 11,
                  backgroundColor: p.hex,
                  borderWidth: accentColor === p.hex ? 2.5 : 0,
                  borderColor: colors.onSurface,
                }}
              />
            ))}
          </View>
        ) : null}
      </View>

      {/* Tabs */}
      <SegmentedButtons
        value={tab}
        onValueChange={(v) => setTab(v as LedgerTab)}
        density="small"
        buttons={[
          { value: "summary", label: "サマリー" },
          { value: "calendar", label: "カレンダー" },
          { value: "entries", label: `明細(${monthEntries.length})` },
          { value: "budgets", label: "予算" },
        ]}
      />

      {!schemaReady ? (
        <View style={[styles.card, { backgroundColor: colors.surfaceVariant }]}>
          <Text variant="bodySmall">
            家計簿のスーパータグ定義がまだローカルに同期されていません。オンライン時に一度同期するとオフラインでも利用できます。
          </Text>
        </View>
      ) : null}

      {loading ? <ActivityIndicator /> : null}
      {error ? <Text accessibilityRole="alert" style={{ color: colors.error }}>{error}</Text> : null}

      {/* SUMMARY TAB */}
      {tab === "summary" ? (
        <View style={{ gap: 12 }}>
          <View style={{ flexDirection: "row", gap: 8 }}>
            <View style={[styles.kpiCard, { backgroundColor: colors.surface, borderColor: colors.outlineVariant, borderTopColor: accentColor }]}>
              <Text variant="labelSmall" style={{ color: colors.onSurfaceVariant }}>今月の支出</Text>
              <Text variant="titleLarge" style={{ fontWeight: "700", marginTop: 4 }}>{formatYen(summary.expense)}</Text>
              <Text variant="bodySmall" style={{ color: summary.expense_diff > 0 ? "#f43f5e" : "#10b981", marginTop: 2 }}>
                前月比 {formatYen(summary.expense_diff, { signed: true })}
              </Text>
            </View>
            <View style={[styles.kpiCard, { backgroundColor: colors.surface, borderColor: colors.outlineVariant, borderTopColor: "#0ea5e9" }]}>
              <Text variant="labelSmall" style={{ color: colors.onSurfaceVariant }}>今月の収入</Text>
              <Text variant="titleLarge" style={{ fontWeight: "700", marginTop: 4 }}>{formatYen(summary.income)}</Text>
              <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant, marginTop: 2 }}>
                収支 {formatYen(summary.balance, { signed: true })}
              </Text>
            </View>
          </View>

          {/* Category breakdown */}
          <View style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant }]}>
            <Text variant="titleSmall" style={{ fontWeight: "700", marginBottom: 8 }}>カテゴリ別支出</Text>
            {summary.categories.length === 0 ? (
              <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>この月の支出はまだありません</Text>
            ) : (
              <View style={{ gap: 10 }}>
                {summary.categories.map((cat) => {
                  const over = cat.budget !== null && cat.budget > 0 && cat.amount > cat.budget;
                  const ratio = cat.budget && cat.budget > 0
                    ? Math.min(100, Math.round((cat.amount / cat.budget) * 100))
                    : Math.min(100, Math.max(4, Math.round(cat.share_pct)));
                  return (
                    <Pressable
                      key={cat.category}
                      onPress={() => {
                        setCategoryFilter(cat.category);
                        setTab("entries");
                      }}
                      style={{ gap: 4 }}
                    >
                      <View style={{ flexDirection: "row", justifyContent: "space-between" }}>
                        <Text variant="bodyMedium" style={{ fontWeight: "600" }}>{cat.category} ({cat.count})</Text>
                        <Text variant="bodyMedium" style={{ fontWeight: "700" }}>
                          {formatYen(cat.amount)} ({cat.share_pct.toFixed(1)}%)
                        </Text>
                      </View>
                      <View style={[styles.barTrack, { backgroundColor: colors.surfaceVariant }]}>
                        <View
                          style={[
                            styles.barFill,
                            { width: `${ratio}%`, backgroundColor: over ? "#f43f5e" : accentColor },
                          ]}
                        />
                      </View>
                      {cat.budget !== null ? (
                        <Text variant="labelSmall" style={{ color: over ? "#f43f5e" : colors.onSurfaceVariant }}>
                          予算 {formatYen(cat.budget)} / {over ? `${formatYen(Math.abs(cat.remaining ?? 0))} 超過` : `残り ${formatYen(cat.remaining ?? 0)}`}
                        </Text>
                      ) : null}
                    </Pressable>
                  );
                })}
              </View>
            )}
          </View>

          {/* 6-month trend bars */}
          <View style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant }]}>
            <Text variant="titleSmall" style={{ fontWeight: "700", marginBottom: 10 }}>月別支出推移（直近6か月）</Text>
            <View style={{ flexDirection: "row", alignItems: "flex-end", height: 110, gap: 8 }}>
              {summary.monthly_trend.map((pt) => {
                const h = Math.max(4, Math.round((pt.expense / maxTrendValue) * 84));
                return (
                  <View key={pt.month} style={{ flex: 1, alignItems: "center", gap: 4 }}>
                    <Text style={{ fontSize: 9, color: colors.onSurfaceVariant }} numberOfLines={1}>
                      {pt.expense > 0 ? `${Math.round(pt.expense / 1000)}k` : "0"}
                    </Text>
                    <View
                      style={{
                        width: "70%",
                        height: h,
                        borderRadius: 6,
                        backgroundColor: pt.month === month ? accentColor : `${accentColor}66`,
                      }}
                    />
                    <Text style={{ fontSize: 10, color: colors.onSurfaceVariant }}>{Number(pt.month.slice(5))}月</Text>
                  </View>
                );
              })}
            </View>
          </View>
        </View>
      ) : null}

      {/* CALENDAR TAB */}
      {tab === "calendar" ? (
        <View style={{ gap: 12 }}>
          <View style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant }]}>
            <View style={{ flexDirection: "row", marginBottom: 6 }}>
              {WEEKDAYS.map((w) => (
                <Text key={w} style={{ flex: 1, textAlign: "center", fontSize: 11, fontWeight: "600", color: colors.onSurfaceVariant }}>
                  {w}
                </Text>
              ))}
            </View>
            <View style={{ flexDirection: "row", flexWrap: "wrap" }}>
              {Array.from({ length: firstWeekday }).map((_, idx) => (
                <View key={`blank-${idx}`} style={{ width: "14.28%", height: 48 }} />
              ))}
              {summary.daily.map((d) => {
                const selected = selectedDate === d.date;
                const alphaHex = ["00", "24", "48", "73", "a6"][d.level] ?? "00";
                return (
                  <Pressable
                    key={d.date}
                    onPress={() => setSelectedDate(d.date)}
                    style={{
                      width: "14.28%",
                      height: 48,
                      padding: 2,
                    }}
                  >
                    <View
                      style={{
                        flex: 1,
                        borderRadius: 8,
                        padding: 3,
                        borderWidth: selected ? 1.5 : 0.5,
                        borderColor: selected ? colors.primary : colors.outlineVariant,
                        backgroundColor: d.level > 0 ? `${accentColor}${alphaHex}` : "transparent",
                        justifyContent: "space-between",
                      }}
                    >
                      <Text style={{ fontSize: 11, fontWeight: "600" }}>{Number(d.date.slice(8))}</Text>
                      {d.expense > 0 ? (
                        <Text style={{ fontSize: 8 }} numberOfLines={1}>
                          {d.expense >= 1000 ? `${Math.round(d.expense / 1000)}k` : d.expense}
                        </Text>
                      ) : null}
                    </View>
                  </Pressable>
                );
              })}
            </View>
          </View>

          {selectedDate ? (
            <View style={{ gap: 8 }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
                <Text variant="titleSmall" style={{ fontWeight: "700" }}>{selectedDate} の明細</Text>
                <Button mode="outlined" compact icon="plus" onPress={() => openCreate(selectedDate)}>
                  この日に記録
                </Button>
              </View>
              {selectedDayEntries.length === 0 ? (
                <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant }}>この日の記録はありません</Text>
              ) : (
                selectedDayEntries.map(renderEntryCard)
              )}
            </View>
          ) : null}
        </View>
      ) : null}

      {/* ENTRIES TAB */}
      {tab === "entries" ? (
        <View style={{ gap: 10 }}>
          <Searchbar placeholder="内容・店舗・メモを検索" value={query} onChangeText={setQuery} />
          <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 6 }}>
            <Chip selected={kindFilter === ""} onPress={() => setKindFilter("")}>すべて</Chip>
            <Chip selected={kindFilter === "支出"} onPress={() => setKindFilter("支出")}>支出</Chip>
            <Chip selected={kindFilter === "収入"} onPress={() => setKindFilter("収入")}>収入</Chip>
            {categoryFilter ? (
              <Chip selected onClose={() => setCategoryFilter("")}>{categoryFilter}</Chip>
            ) : null}
          </ScrollView>
          {filteredEntries.length === 0 ? (
            <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant, textAlign: "center", paddingVertical: 16 }}>
              条件に一致する取引はありません
            </Text>
          ) : (
            filteredEntries.map(renderEntryCard)
          )}
        </View>
      ) : null}

      {/* BUDGETS TAB */}
      {tab === "budgets" ? (
        <View style={{ gap: 12 }}>
          <View style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant, gap: 8 }]}>
            <Text variant="titleSmall" style={{ fontWeight: "700" }}>予算を設定</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 6 }}>
              {BUDGET_CATEGORIES.map((c) => (
                <Chip key={c} selected={budgetCat === c} onPress={() => setBudgetCat(c)} compact>
                  {c}
                </Chip>
              ))}
            </ScrollView>
            <View style={{ flexDirection: "row", gap: 8, alignItems: "center" }}>
              <TextInput
                mode="outlined"
                dense
                keyboardType="numeric"
                label="予算額 (円)"
                value={budgetAmount}
                onChangeText={setBudgetAmount}
                style={{ flex: 1 }}
              />
              <Button
                mode="contained"
                buttonColor={accentColor}
                textColor="#ffffff"
                loading={savingBudget}
                disabled={savingBudget || !budgetAmount.trim()}
                onPress={() => void handleSaveBudget()}
              >
                保存
              </Button>
            </View>
            <SegmentedButtons
              value={budgetScope}
              onValueChange={(v) => setBudgetScope(v as "month" | "default")}
              density="small"
              buttons={[
                { value: "month", label: `${formatMonthLabel(month)}のみ` },
                { value: "default", label: "毎月の既定予算" },
              ]}
            />
          </View>

          {summary.budgets.length === 0 ? (
            <Text variant="bodySmall" style={{ color: colors.onSurfaceVariant, textAlign: "center", paddingVertical: 12 }}>
              予算はまだ設定されていません
            </Text>
          ) : (
            summary.budgets.map((b) => {
              const spent = b.category === "全体"
                ? summary.expense
                : summary.categories.find((c) => c.category === b.category)?.amount ?? 0;
              const remaining = b.amount - spent;
              const pct = b.amount > 0 ? Math.min(100, Math.round((spent / b.amount) * 100)) : 0;
              return (
                <View key={b.id} style={[styles.card, { backgroundColor: colors.surface, borderColor: colors.outlineVariant, gap: 6 }]}>
                  <View style={{ flexDirection: "row", justifyContent: "space-between" }}>
                    <Text variant="titleSmall" style={{ fontWeight: "700" }}>
                      {b.category} {b.is_default ? "(既定)" : ""}
                    </Text>
                    <Text variant="bodyMedium">{formatYen(b.amount)}</Text>
                  </View>
                  <View style={[styles.barTrack, { backgroundColor: colors.surfaceVariant }]}>
                    <View
                      style={[
                        styles.barFill,
                        { width: `${pct}%`, backgroundColor: remaining < 0 ? "#f43f5e" : accentColor },
                      ]}
                    />
                  </View>
                  <Text variant="bodySmall" style={{ color: remaining < 0 ? "#f43f5e" : colors.onSurfaceVariant }}>
                    実績 {formatYen(spent)} / {remaining < 0 ? `${formatYen(Math.abs(remaining))} 超過` : `残り ${formatYen(remaining)}`}
                  </Text>
                </View>
              );
            })
          )}
        </View>
      ) : null}

      {/* ADD / EDIT MODAL */}
      <Modal visible={formVisible} animationType="slide" onRequestClose={() => setFormVisible(false)}>
        <ScrollView style={{ flex: 1, backgroundColor: colors.background }} contentContainerStyle={{ padding: 16, gap: 12 }}>
          <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
            <Text variant="titleLarge" style={{ fontWeight: "700" }}>{editingId ? "取引を編集" : "取引を記録"}</Text>
            <IconButton icon="close" onPress={() => setFormVisible(false)} />
          </View>

          <SegmentedButtons
            value={formKind}
            onValueChange={(v) => {
              const next = v as "支出" | "収入";
              setFormKind(next);
              if (next === "収入") setFormCategory("給与・収入");
              else if (formCategory === "給与・収入") setFormCategory("食費");
            }}
            buttons={[
              { value: "支出", label: "支出" },
              { value: "収入", label: "収入" },
            ]}
          />

          <TextInput mode="outlined" label="金額 (円) *" keyboardType="numeric" value={formAmount} onChangeText={setFormAmount} />
          <TextInput mode="outlined" label="取引内容 *" value={formTitle} onChangeText={setFormTitle} />
          <TextInput mode="outlined" label="取引日 (YYYY-MM-DD) *" value={formDate} onChangeText={setFormDate} />

          <Text variant="labelMedium">カテゴリ</Text>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
            {LEDGER_CATEGORIES.map((c) => (
              <Chip key={c} selected={formCategory === c} onPress={() => setFormCategory(c)} compact>
                {c}
              </Chip>
            ))}
          </View>

          <Text variant="labelMedium">支払い方法</Text>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
            {PAYMENT_METHODS.map((m) => (
              <Chip key={m} selected={formPayment === m} onPress={() => setFormPayment(formPayment === m ? "" : m)} compact>
                {m}
              </Chip>
            ))}
          </View>

          <TextInput mode="outlined" label="店舗・購入先" value={formMerchant} onChangeText={setFormMerchant} />
          <TextInput mode="outlined" label="補足メモ" value={formMemo} onChangeText={setFormMemo} multiline />

          <View style={{ flexDirection: "row", justifyContent: "flex-end", gap: 8, paddingTop: 8 }}>
            <Button mode="text" onPress={() => setFormVisible(false)}>キャンセル</Button>
            <Button
              mode="contained"
              buttonColor={accentColor}
              textColor="#ffffff"
              loading={saving}
              disabled={saving}
              onPress={() => void handleSaveEntry()}
            >
              {editingId ? "更新する" : "記録する"}
            </Button>
          </View>
        </ScrollView>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  headerCard: {
    borderRadius: 16,
    borderWidth: 1,
    borderTopWidth: 3,
    padding: 10,
  },
  card: {
    borderRadius: 16,
    borderWidth: 1,
    padding: 14,
  },
  kpiCard: {
    flex: 1,
    borderRadius: 16,
    borderWidth: 1,
    borderTopWidth: 3,
    padding: 12,
  },
  entryCard: {
    flexDirection: "row",
    alignItems: "center",
    borderRadius: 14,
    borderWidth: 1,
    padding: 12,
    gap: 8,
  },
  barTrack: {
    height: 7,
    borderRadius: 4,
    overflow: "hidden",
  },
  barFill: {
    height: "100%",
    borderRadius: 4,
  },
});
