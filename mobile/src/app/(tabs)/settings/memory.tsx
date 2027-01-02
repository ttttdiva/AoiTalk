import React, { useCallback, useMemo, useState } from "react";
import { Alert, ScrollView, StyleSheet, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { goBackOrReplace } from "../../../lib/navigation";
import {
  ActivityIndicator,
  Button,
  Chip,
  Dialog,
  Portal,
  Surface,
  Text,
  TextInput,
} from "react-native-paper";
import { format } from "date-fns";
import { useAuth } from "../../../contexts/AuthContext";
import { memoryApi } from "../../../lib/memory-api";
import { ScreenHeader } from "../../../components/screen-header";
import type { ScopedMemory } from "../../../types/api";

type PersonalFact = { category: string; field: string; value: string; observed_on: string };

function readPersonalFact(memory: ScopedMemory): PersonalFact | undefined {
  const fact = memory.structured_data?.personal_fact;
  if (!fact || typeof fact !== "object" || Array.isArray(fact)) return undefined;
  const data = fact as Record<string, unknown>;
  if (typeof data.category !== "string" || typeof data.field !== "string" || typeof data.value !== "string") return undefined;
  return { category: data.category, field: data.field, value: data.value,
    observed_on: typeof data.observed_on === "string" ? data.observed_on : "" };
}

type EditingState = {
  mode: "create" | "edit";
  memory?: ScopedMemory;
};

function formatMemoryDate(value?: string | null): string {
  if (!value) return "日時不明";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "日時不明";
  return format(date, "yyyy/MM/dd HH:mm");
}

export default function SettingsMemoryScreen() {
  const router = useRouter();
  const { isAuthenticated } = useAuth();
  const [memories, setMemories] = useState<ScopedMemory[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [editing, setEditing] = useState<EditingState | null>(null);
  const [draftContent, setDraftContent] = useState("");
  const [draftMemoryType, setDraftMemoryType] = useState("fact");
  const [draftFact, setDraftFact] = useState<PersonalFact | undefined>();

  const activeCount = useMemo(
    () => memories.filter((memory) => memory.status === "active").length,
    [memories],
  );

  const loadMemories = useCallback(async () => {
    if (!isAuthenticated) {
      setMemories([]);
      return;
    }
    setLoading(true);
    try {
      setMemories(await memoryApi.list({ scope: "user" }));
    } catch (error) {
      Alert.alert(
        "User Memory",
        error instanceof Error
          ? error.message
          : "メモリ一覧の取得に失敗しました。",
      );
    } finally {
      setLoading(false);
    }
  }, [isAuthenticated]);

  useFocusEffect(
    useCallback(() => {
      void loadMemories();
    }, [loadMemories]),
  );

  const openCreateDialog = useCallback(() => {
    setDraftContent("");
    setDraftMemoryType("fact");
    setDraftFact(undefined);
    setEditing({ mode: "create" });
  }, []);

  const openEditDialog = useCallback((memory: ScopedMemory) => {
    setDraftContent(memory.content);
    setDraftMemoryType(memory.memory_type || "fact");
    setDraftFact(readPersonalFact(memory));
    setEditing({ mode: "edit", memory });
  }, []);

  const closeDialog = useCallback(() => {
    if (saving) return;
    setEditing(null);
  }, [saving]);

  const saveMemory = useCallback(async () => {
    const content = draftFact ? draftFact.category.trim() + " / " + draftFact.field.trim() + ": " + draftFact.value.trim() : draftContent.trim();
    const memoryType = draftFact ? "fact" : draftMemoryType.trim() || "fact";
    const structuredData = draftFact ? {
      ...(editing?.memory?.structured_data ?? {}),
      personal_fact: {
        category: draftFact.category.trim(), field: draftFact.field.trim(), value: draftFact.value.trim(),
        ...(draftFact.observed_on.trim() ? { observed_on: draftFact.observed_on.trim() } : {}),
      },
    } : undefined;
    if (!content || (draftFact && !(draftFact.category.trim() && draftFact.field.trim() && draftFact.value.trim()))) {
      Alert.alert("User Memory", "メモリ内容を入力してください。");
      return;
    }
    if (!editing) return;

    setSaving(true);
    try {
      if (editing.mode === "create") {
        const created = await memoryApi.create({
          content,
          scope: "user",
          memoryType,
          ...(structuredData ? { structuredData } : {}),
          status: "active",
        });
        setMemories((prev) => [created, ...prev.filter((item) => item.id !== created.id && !(created.dedupe_key && item.dedupe_key === created.dedupe_key))]);
      } else if (editing.memory) {
        const updated = await memoryApi.update(editing.memory.id, {
          version: editing.memory.version,
          content,
          memoryType,
          ...(structuredData ? { structuredData } : {}),
        });
        setMemories((prev) => [updated, ...prev.filter((item) => item.id !== editing.memory?.id && item.id !== updated.id)]);
      }
      setEditing(null);
    } catch (error) {
      Alert.alert(
        "User Memory",
        error instanceof Error ? error.message : "メモリの保存に失敗しました。",
      );
    } finally {
      setSaving(false);
    }
  }, [draftMemoryType, draftContent, draftFact, editing]);

  const deleteMemory = useCallback((memory: ScopedMemory) => {
    Alert.alert("User Memory", "このメモリを削除しますか？", [
      { text: "キャンセル", style: "cancel" },
      {
        text: "削除",
        style: "destructive",
        onPress: () => {
          void (async () => {
            try {
              await memoryApi.delete(memory.id, memory.version);
              setMemories((prev) => prev.filter((item) => item.id !== memory.id));
            } catch (error) {
              Alert.alert(
                "User Memory",
                error instanceof Error
                  ? error.message
                  : "メモリの削除に失敗しました。",
              );
            }
          })();
        },
      },
    ]);
  }, []);

  const deleteAllMemories = useCallback(() => {
    Alert.alert(
      "User Memory",
      "全てのメモリを削除しますか？この操作は取り消せません。",
      [
        { text: "キャンセル", style: "cancel" },
        {
          text: "全削除",
          style: "destructive",
          onPress: () => {
            void (async () => {
              try {
                await memoryApi.deleteAll();
                setMemories([]);
              } catch (error) {
                Alert.alert(
                  "User Memory",
                  error instanceof Error
                    ? error.message
                    : "メモリの全削除に失敗しました。",
                );
              }
            })();
          },
        },
      ],
    );
  }, []);

  return (
    <View style={styles.container}>
      <ScreenHeader
        title="User Memory"
        subtitle="会話から保存されたユーザー情報を確認・編集します。"
        onBack={() => goBackOrReplace(router, "/(tabs)/settings")}
      />
      <ScrollView style={styles.scroll} contentContainerStyle={styles.content}>
        <Surface style={styles.card} elevation={0}>
          <View style={styles.sectionHeader}>
            <View>
              <Text style={styles.cardTitle}>Saved Memories</Text>
              <Text style={styles.helperText}>
                有効なメモリはサーバー側チャットのプロンプトへ簡潔に挿入されます。
              </Text>
            </View>
            {memories.length > 0 ? (
              <Chip compact style={styles.countChip} textStyle={styles.countChipText}>
                {activeCount}/{memories.length} active
              </Chip>
            ) : null}
          </View>

          {!isAuthenticated ? (
            <View style={styles.emptyBlock}>
              <Text style={styles.emptyText}>
                ユーザーメモリはサーバーログイン中のみ利用できます。
              </Text>
              <Button
                mode="outlined"
                textColor="#89b4fa"
                onPress={() => router.push("/(auth)/login")}
              >
                サーバーにログイン
              </Button>
            </View>
          ) : loading ? (
            <ActivityIndicator color="#7c3aed" style={styles.loader} />
          ) : memories.length === 0 ? (
            <View style={styles.emptyBlock}>
              <Text style={styles.emptyText}>
                メモリはまだありません。会話を通じて自動的に記憶されます。
              </Text>
              <Button mode="contained" buttonColor="#7c3aed" onPress={openCreateDialog}>
                手動で追加
              </Button>
            </View>
          ) : (
            <View style={styles.memoryList}>
              {memories.map((memory) => (
                <Surface key={memory.id} style={styles.memoryCard} elevation={0}>
                  <View style={styles.memoryTopRow}>
                    <View style={{ flex: 1 }}>
                      <Text style={styles.memoryText}>{memory.content}</Text>
                      <View style={styles.metaRow}>
                        <Chip compact style={styles.metaChip} textStyle={styles.metaChipText}>
                          {memory.source_type || "manual"}
                        </Chip>
                        <Chip compact style={styles.metaChip} textStyle={styles.metaChipText}>
                          {readPersonalFact(memory) ? "個人情報" : memory.memory_type || "fact"}
                        </Chip>
                        <Chip compact style={styles.metaChip} textStyle={styles.metaChipText}>
                          {memory.status}
                        </Chip>
                      </View>
                    </View>
                  </View>
                  <Text style={styles.memoryDate}>
                    Updated {formatMemoryDate(memory.updated_at || memory.created_at)}
                  </Text>
                  <View style={styles.actions}>
                    <Button
                      compact
                      mode="outlined"
                      textColor="#89b4fa"
                      onPress={() => openEditDialog(memory)}
                    >
                      編集
                    </Button>
                    <Button
                      compact
                      mode="text"
                      textColor="#f38ba8"
                      onPress={() => deleteMemory(memory)}
                    >
                      削除
                    </Button>
                  </View>
                </Surface>
              ))}
            </View>
          )}

          {isAuthenticated ? (
            <View style={styles.footerActions}>
              <Button
                mode="contained"
                buttonColor="#7c3aed"
                onPress={openCreateDialog}
              >
                メモリを追加
              </Button>
              <Button mode="outlined" textColor="#89b4fa" onPress={loadMemories}>
                更新
              </Button>
              {memories.length > 0 ? (
                <Button mode="text" textColor="#f38ba8" onPress={deleteAllMemories}>
                  全削除
                </Button>
              ) : null}
            </View>
          ) : null}
        </Surface>
      </ScrollView>

      <Portal>
        <Dialog visible={!!editing} onDismiss={closeDialog} style={styles.dialog}>
          <Dialog.Title style={styles.dialogTitle}>
            {editing?.mode === "create" ? "メモリを追加" : "メモリを編集"}
          </Dialog.Title>
          <Dialog.Content>
            {editing?.mode === "create" && <Button mode="outlined" onPress={() => setDraftFact(draftFact ? undefined : { category: "", field: "", value: "", observed_on: "" })}>
              {draftFact ? "通常のメモリに切り替え" : "個人情報を登録"}
            </Button>}
            {draftFact ? <>
              {([
                ["category", "分類"], ["field", "項目"], ["value", "値"], ["observed_on", "確認日（YYYY-MM-DD、任意）"],
              ] as const).map(([key, label]) => <TextInput
                key={key}
                label={label}
                mode="outlined"
                value={draftFact[key]}
                disabled={editing?.mode === "edit" && (key === "category" || key === "field")}
                onChangeText={(value) => setDraftFact({ ...draftFact, [key]: value })}
                maxLength={key === "category" ? 48 : key === "field" ? 80 : key === "observed_on" ? 10 : 500}
                style={styles.dialogInput}
              />)}
            </> : <>
            <Text style={styles.dialogLabel}>内容</Text>
            <TextInput
              mode="outlined"
              value={draftContent}
              onChangeText={setDraftContent}
              multiline
              style={styles.dialogInput}
              outlineColor="#585b70"
              activeOutlineColor="#7c3aed"
              textColor="#cdd6f4"
            />
            <Text style={styles.dialogLabel}>種類</Text>
            <TextInput
              mode="outlined"
              value={draftMemoryType}
              onChangeText={setDraftMemoryType}
              autoCapitalize="none"
              style={styles.dialogInput}
              outlineColor="#585b70"
              activeOutlineColor="#7c3aed"
              textColor="#cdd6f4"
            />
            </>}
          </Dialog.Content>
          <Dialog.Actions>
            <Button onPress={closeDialog} disabled={saving} textColor="#a6adc8">
              キャンセル
            </Button>
            <Button onPress={saveMemory} loading={saving} textColor="#89b4fa">
              保存
            </Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#11111b" },
  scroll: { flex: 1 },
  content: { paddingBottom: 32 },
  card: {
    backgroundColor: "#1e1e2e",
    borderRadius: 16,
    padding: 16,
    margin: 16,
  },
  sectionHeader: {
    flexDirection: "row",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: 12,
    marginBottom: 12,
  },
  cardTitle: { color: "#cdd6f4", fontSize: 18, fontWeight: "700" },
  helperText: { color: "#a6adc8", marginTop: 4, lineHeight: 20 },
  countChip: { backgroundColor: "#313244", alignSelf: "flex-start" },
  countChipText: { color: "#cdd6f4", fontSize: 11 },
  loader: { marginVertical: 32 },
  emptyBlock: { gap: 16, paddingVertical: 16 },
  emptyText: { color: "#a6adc8", lineHeight: 20 },
  memoryList: { gap: 12 },
  memoryCard: {
    backgroundColor: "#181825",
    borderColor: "#313244",
    borderRadius: 12,
    borderWidth: 1,
    padding: 12,
  },
  memoryTopRow: { flexDirection: "row", gap: 12, alignItems: "flex-start" },
  memoryText: { color: "#cdd6f4", fontSize: 15, lineHeight: 22 },
  metaRow: { flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 10 },
  metaChip: { backgroundColor: "#313244" },
  metaChipText: { color: "#a6adc8", fontSize: 11 },
  memoryDate: { color: "#6c7086", fontSize: 12, marginTop: 10 },
  actions: { flexDirection: "row", justifyContent: "flex-end", gap: 8, marginTop: 8 },
  footerActions: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 16 },
  dialog: { backgroundColor: "#1e1e2e" },
  dialogTitle: { color: "#cdd6f4" },
  dialogLabel: { color: "#a6adc8", marginBottom: 6, marginTop: 8 },
  dialogInput: { backgroundColor: "#181825", marginBottom: 8 },
});
