import React from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import type { RepositoryWork } from "../../repositories/repository-reads";
export function RepositoryCard({
  name,
  kind,
  work,
  onPress,
}: {
  name: string;
  kind: string;
  work: RepositoryWork | null;
  onPress: () => void;
}) {
  const states = work?.counts.states;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`${name}のリポジトリを開く`}
      onPress={onPress}
      style={styles.card}
    >
      <Text style={styles.name}>{name}</Text>
      <Text style={styles.kind}>
        {kind === "app" || kind === "managed"
          ? "AoiTalk の App"
          : kind === "parent"
            ? "親フォルダ"
            : "外のリポジトリ"}
      </Text>
      {states ? (
        <View>
          <Text style={styles.meta}>
            作業中 {states.working ?? 0}　反映待ち{" "}
            {states.awaiting_integration ?? 0}　片付け待ち{" "}
            {states.awaiting_cleanup ?? 0}
          </Text>
          <Text style={styles.meta}>
            {work?.status.available
              ? work.status.dirty === null
                ? "変更状態未取得"
                : work.status.dirty
                  ? "未 commit の変更あり"
                  : "変更なし"
              : "変更状態未取得"}
          </Text>
        </View>
      ) : (
        <Text style={styles.meta}>状態未取得</Text>
      )}
    </Pressable>
  );
}
const styles = StyleSheet.create({
  card: {
    backgroundColor: "#1e1e2e",
    borderColor: "#313244",
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    marginBottom: 10,
  },
  name: { color: "#cdd6f4", fontWeight: "700", fontSize: 16 },
  kind: { color: "#94e2d5", fontSize: 12, marginTop: 3 },
  meta: { color: "#a6adc8", fontSize: 12, marginTop: 5 },
});
