import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Pressable, RefreshControl, ScrollView, StyleSheet, View } from "react-native";
import { ActivityIndicator, SegmentedButtons, Surface, Text } from "react-native-paper";
import { useRouter } from "expo-router";
import { ScreenHeader } from "../../components/screen-header";
import { goBackOrReplace } from "../../lib/navigation";
import { personalFinanceApi, type FinanceEntry } from "../../lib/personal-finance-api";
import { financeErrorText, formatMinor } from "./finance-import-labels";
import { FinanceEntryDetailPanel } from "./finance-entry-detail-panel";
import { FinanceImportReviewPanel } from "./finance-import-review-panel";

type TabMode = "import" | "ledger";

export function PersonalFinanceScreen() {
  const router = useRouter();
  const [tab, setTab] = useState<TabMode>("import");
  const [entries, setEntries] = useState<FinanceEntry[]>([]);
  const [loadingEntries, setLoadingEntries] = useState(false);
  const [entriesError, setEntriesError] = useState<string | null>(null);
  const [selectedRowRef, setSelectedRowRef] = useState<string | null>(null);

  const loadEntries = useCallback(async () => {
    setLoadingEntries(true);
    setEntriesError(null);
    try {
      const page = await personalFinanceApi.entries();
      setEntries(page.entries);
    } catch (err) {
      setEntriesError(financeErrorText(err));
    } finally {
      setLoadingEntries(false);
    }
  }, []);

  useEffect(() => {
    void loadEntries();
  }, [loadEntries]);

  const summary = useMemo(() => {
    let income = 0;
    let expense = 0;
    for (const item of entries) {
      if (item.currency !== "JPY") continue;
      if (item.kind === "income") income += item.amount_minor;
      else expense += item.amount_minor;
    }
    return { income, expense, net: income - expense };
  }, [entries]);

  const selectedEntry = useMemo(
    () => entries.find((e) => e.row_ref === selectedRowRef) ?? null,
    [entries, selectedRowRef],
  );

  return (
    <View style={styles.container} testID="personal-finance-screen">
      <ScreenHeader
        title="家計・個人財務"
        onBack={() => goBackOrReplace(router, "/(tabs)/chat")}
      />

      <View style={styles.tabWrap}>
        <SegmentedButtons
          value={tab}
          onValueChange={(value) => setTab(value as TabMode)}
          density="small"
          buttons={[
            { value: "import", label: "明細取込・重複確認", icon: "file-import-outline" },
            { value: "ledger", label: `台帳・訂正 (${entries.length})`, icon: "book-open-variant" },
          ]}
        />
      </View>

      <ScrollView
        style={styles.scroll}
        contentContainerStyle={styles.scrollContent}
        refreshControl={
          <RefreshControl refreshing={loadingEntries} onRefresh={() => void loadEntries()} />
        }
      >
        {tab === "import" ? (
          <FinanceImportReviewPanel onRegisteredOrChanged={() => void loadEntries()} />
        ) : (
          <View testID="finance-ledger-tab">
            <Surface style={styles.summaryCard} elevation={1}>
              <View style={styles.summaryCol}>
                <Text style={styles.summaryLabel}>収入</Text>
                <Text style={[styles.summaryValue, styles.incomeText]}>
                  +{formatMinor(summary.income, "JPY")}
                </Text>
              </View>
              <View style={styles.summaryCol}>
                <Text style={styles.summaryLabel}>支出</Text>
                <Text style={[styles.summaryValue, styles.expenseText]}>
                  −{formatMinor(summary.expense, "JPY")}
                </Text>
              </View>
              <View style={styles.summaryCol}>
                <Text style={styles.summaryLabel}>差引</Text>
                <Text style={styles.summaryValue}>
                  {summary.net >= 0 ? "+" : "−"}
                  {formatMinor(Math.abs(summary.net), "JPY")}
                </Text>
              </View>
            </Surface>

            {selectedEntry ? (
              <FinanceEntryDetailPanel
                entry={selectedEntry}
                onClose={() => setSelectedRowRef(null)}
                onCorrected={(newRowRef) => {
                  setSelectedRowRef(newRowRef);
                  void loadEntries();
                }}
              />
            ) : null}

            {entriesError ? <Text style={styles.errorText}>{entriesError}</Text> : null}

            {loadingEntries && entries.length === 0 ? (
              <ActivityIndicator style={styles.loader} />
            ) : entries.length === 0 ? (
              <Surface style={styles.emptyCard} elevation={1}>
                <Text style={styles.muted}>確認済みの家計明細はまだありません。</Text>
              </Surface>
            ) : (
              entries.map((entry) => {
                const isSelected = entry.row_ref === selectedRowRef;
                return (
                  <Surface
                    key={entry.row_ref}
                    style={[styles.entryCard, isSelected && styles.entryCardSelected]}
                    elevation={1}
                    testID={`finance-entry-${entry.row_ref}`}
                  >
                    <Pressable onPress={() => setSelectedRowRef(isSelected ? null : entry.row_ref)}>
                      <View style={styles.entryRow}>
                        <View style={styles.flex1}>
                          <Text style={styles.entryTitle}>
                            {entry.description || entry.category || "（内容なし）"}
                          </Text>
                          <Text style={styles.entrySub}>
                            {entry.occurred_on} / {entry.account_alias}
                            {entry.category ? ` / ${entry.category}` : ""}
                          </Text>
                        </View>
                        <Text
                          style={[
                            styles.entryAmount,
                            entry.kind === "income" ? styles.incomeText : styles.expenseText,
                          ]}
                        >
                          {entry.kind === "income" ? "+" : "−"}
                          {formatMinor(entry.amount_minor, entry.currency)}
                        </Text>
                      </View>
                    </Pressable>
                  </Surface>
                );
              })
            )}
          </View>
        )}
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#11111b" },
  tabWrap: { paddingHorizontal: 12, paddingVertical: 8 },
  scroll: { flex: 1 },
  scrollContent: { padding: 12, paddingBottom: 32 },
  summaryCard: {
    flexDirection: "row",
    justifyContent: "space-between",
    backgroundColor: "#1e1e2e",
    borderRadius: 12,
    padding: 12,
    marginBottom: 12,
  },
  summaryCol: { alignItems: "center", flex: 1 },
  summaryLabel: { color: "#a6adc8", fontSize: 11 },
  summaryValue: { color: "#cdd6f4", fontSize: 14, fontWeight: "700", marginTop: 2 },
  incomeText: { color: "#a6e3a1" },
  expenseText: { color: "#f38ba8" },
  errorText: { color: "#f38ba8", marginBottom: 10, fontSize: 13 },
  loader: { marginVertical: 24 },
  emptyCard: { backgroundColor: "#1e1e2e", borderRadius: 12, padding: 14 },
  muted: { color: "#a6adc8", fontSize: 13 },
  entryCard: {
    backgroundColor: "#1e1e2e",
    borderRadius: 10,
    padding: 12,
    marginBottom: 8,
  },
  entryCardSelected: { borderWidth: 1, borderColor: "#89b4fa" },
  entryRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  flex1: { flex: 1, marginRight: 8 },
  entryTitle: { color: "#cdd6f4", fontSize: 14, fontWeight: "600" },
  entrySub: { color: "#a6adc8", fontSize: 12, marginTop: 2 },
  entryAmount: { fontSize: 14, fontWeight: "700" },
});
