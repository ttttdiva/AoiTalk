import React, { useEffect, useState } from "react";
import { Pressable, View } from "react-native";
import { Icon, Text, useTheme } from "react-native-paper";
import { useSyncStatusStore } from "../../stores/sync-status";
import { formatYen, getLocalDailyLedger, type LocalDailyLedger } from "../../lib/ledger-local";

/**
 * Daily page reference strip on Mobile: queries local SQLite ledger records
 * for `dayDate` without duplicating transaction data into the Daily note.
 */
export function DailyLedgerCard({
  dayDate,
  onOpenNode,
}: {
  dayDate: string;
  onOpenNode: (nodeId: string) => void;
}) {
  const { colors } = useTheme();
  const syncFinished = useSyncStatusStore((state) => state.lastFinishedAt);
  const [data, setData] = useState<LocalDailyLedger | null>(null);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    let active = true;
    void getLocalDailyLedger(dayDate)
      .then((res) => {
        if (active) setData(res);
      })
      .catch(() => {
        /* Silently omit when local ledger schema is not yet synced */
      });
    return () => {
      active = false;
    };
  }, [dayDate, syncFinished]);

  if (!data || data.count === 0) return null;

  return (
    <View
      style={{
        marginBottom: 10,
        borderRadius: 12,
        borderWidth: 1,
        borderColor: "rgba(16, 185, 129, 0.3)",
        backgroundColor: "rgba(16, 185, 129, 0.08)",
        padding: 10,
      }}
    >
      <Pressable
        onPress={() => setExpanded((v) => !v)}
        style={{ flexDirection: "row", alignItems: "center", justifyContent: "space-between" }}
      >
        <View style={{ flexDirection: "row", alignItems: "center", gap: 6 }}>
          <Icon source={expanded ? "chevron-down" : "chevron-right"} size={16} color={colors.onSurfaceVariant} />
          <Icon source="wallet-outline" size={16} color="#10b981" />
          <Text variant="labelMedium" style={{ fontWeight: "700" }}>
            この日の家計簿 ({data.count}件)
          </Text>
        </View>
        <View style={{ flexDirection: "row", gap: 8 }}>
          {data.expense > 0 ? (
            <Text variant="labelMedium" style={{ fontWeight: "700" }}>
              支出 {formatYen(data.expense)}
            </Text>
          ) : null}
          {data.income > 0 ? (
            <Text variant="labelMedium" style={{ fontWeight: "700", color: "#10b981" }}>
              収入 +{formatYen(data.income)}
            </Text>
          ) : null}
        </View>
      </Pressable>

      {expanded ? (
        <View style={{ marginTop: 8, gap: 6, borderTopWidth: 0.5, borderTopColor: "rgba(16, 185, 129, 0.25)", paddingTop: 6 }}>
          {data.entries.map((entry) => (
            <Pressable
              key={entry.id}
              onPress={() => onOpenNode(entry.id)}
              style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", paddingVertical: 3 }}
            >
              <Text variant="bodySmall" numberOfLines={1} style={{ flex: 1 }}>
                [{entry.category}] {entry.title}
              </Text>
              <Text variant="bodySmall" style={{ fontWeight: "700" }}>
                {entry.kind === "収入" ? `+${formatYen(entry.amount)}` : formatYen(entry.amount)}
              </Text>
            </Pressable>
          ))}
        </View>
      ) : null}
    </View>
  );
}
