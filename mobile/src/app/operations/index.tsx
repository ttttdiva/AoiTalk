import { workspacePalette } from "../../components/workspace-palette";
import React, { useState } from "react";
import { ScrollView, StyleSheet, View } from "react-native";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Button, Text } from "react-native-paper";
import { JobsPanel } from "../../features/jobs/jobs-panel";
import { useProject } from "../../contexts/ProjectContext";
import { ScreenHeader } from "../../components/screen-header";

export default function OperationsScreen() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { selectedProjectId } = useProject();
  const [projectOnly, setProjectOnly] = useState(false);
  return <View style={styles.screen}>
    <ScreenHeader title="Operations" right={<View style={styles.headerActions}>
      <Button compact accessibilityLabel="オートメーションを開く" onPress={() => router.push("/operations/automations")}>自動化</Button>
      <Button compact accessibilityLabel="共有リソースを開く" onPress={() => router.push("/operations/resources")}>資源</Button>
      <Button compact accessibilityLabel="Agent一覧を開く" onPress={() => router.push("/operations/agents")}>Agent</Button>
      <Button compact testID="operations-crowdworks-entry" accessibilityLabel="受注案件の一覧を開く" onPress={() => router.push("/operations/crowdworks")}>受注案件</Button>
    </View>} />
    <ScrollView contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 24 }]}>
      <Text style={styles.note}>{projectOnly && selectedProjectId ? "選択中の Project の Job" : "全 Job"}</Text>
      <Button disabled={!selectedProjectId} onPress={() => setProjectOnly(value => !value)}>{projectOnly ? "全 Job を表示" : "選択中の Project を表示"}</Button>
      <JobsPanel allowCreate defaultProjectId={selectedProjectId} projectId={projectOnly ? selectedProjectId : null} />
    </ScrollView>
  </View>;
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: workspacePalette.background },
  headerActions: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", minWidth: 0, maxWidth: "100%" },
  content: { padding: 16 },
  note: { color: workspacePalette.muted, marginBottom: 12 },
});
