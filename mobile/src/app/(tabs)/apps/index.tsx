import { workspacePalette } from "../../../components/workspace-palette";
import React, { useCallback, useRef, useState } from "react";
import {
  FlatList,
  RefreshControl,
  StyleSheet,
  View,
} from "react-native";
import {
  ActivityIndicator,
  Button,
  Dialog,
  FAB,
  Icon,
  Portal,
  Surface,
  Text,
  TextInput,
  TouchableRipple,
} from "react-native-paper";
import { useFocusEffect, useRouter } from "expo-router";
import { ScreenHeader } from "../../../components/screen-header";
import { useProject } from "../../../contexts/ProjectContext";
import { useAuth } from "../../../contexts/AuthContext";
import { useNetworkStore } from "../../../stores/network";
import { appsRepo } from "../../../repositories/apps";
import { RepositoryCard } from "../../../components/apps/repository-card";
import { repositoryReads, type Dashboard, type Read } from "../../../repositories/repository-reads";
import type { AppSummary } from "../../../lib/apps-api";

type ListedRepository = { id: string; name: string; kind: string; app_id?: string | null; parent_id?: string | null };

const SURFACE = workspacePalette.surface;
const BACKGROUND = workspacePalette.background;
const TEXT = workspacePalette.text;
const MUTED = workspacePalette.muted;

function permissionLabel(permission: string | null | undefined): string {
  return permission ? `権限: ${permission}` : "権限情報なし";
}

export function AppListItem({ app, onPress }: { app: AppSummary; onPress: () => void }) {
  return (
    <Surface style={styles.card} elevation={1}>
      <TouchableRipple
        style={styles.cardTouchable}
        onPress={onPress}
        accessibilityRole="button"
        accessibilityLabel={`${app.name}を開く`}
        rippleColor="rgba(137, 180, 250, 0.16)"
      >
        <View testID="app-card-row" style={styles.cardRow}>
          <View testID="app-card-icon-circle" style={styles.iconCircle}>
            <Icon source="application-brackets-outline" size={24} color="#89b4fa" />
          </View>
          <View testID="app-card-copy" style={styles.cardCopy}>
            <Text testID="app-card-title" style={styles.cardTitle} numberOfLines={2} allowFontScaling>
              {app.name}
            </Text>
            <Text testID="app-card-slug" style={styles.cardSlug} numberOfLines={1} allowFontScaling>
              {app.slug}
            </Text>
            <Text testID="app-card-permission" style={styles.cardMeta} numberOfLines={1} allowFontScaling>
              {permissionLabel(app.permission)}
            </Text>
            {app.description ? (
              <Text testID="app-card-description" style={styles.cardDescription} numberOfLines={2} allowFontScaling>
                {app.description}
              </Text>
            ) : null}
            {app.related_project_ids && app.related_project_ids.length > 0 ? (
              <Text testID="app-card-related" style={styles.cardRelated} numberOfLines={1} allowFontScaling>
                Project {app.related_project_ids.length}件
              </Text>
            ) : null}
          </View>
        </View>
      </TouchableRipple>
    </Surface>
  );
}

export default function AppsListScreen() {
  const router = useRouter();
  const { selectedProjectId } = useProject();
  const { isAuthenticated, user } = useAuth();
  const online = useNetworkStore((state) => state.connected ?? state.online);
  const actor = useRef(user?.user_id); actor.current = user?.user_id;
  const canRegister = isAuthenticated && user?.role === "admin" && online;
  const [repositories, setRepositories] = useState<Read<ListedRepository[]>>({ state: "unavailable", data: null });
  const [dashboard, setDashboard] = useState<Read<Dashboard>>({ state: "unavailable", data: null });
  const [filter, setFilter] = useState<"all" | "app" | "external" | "parent">("all");
  const [registerKind, setRegisterKind] = useState<"external" | "parent" | null>(null);
  const [registerPath, setRegisterPath] = useState("");
  const [apps, setApps] = useState<AppSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [createVisible, setCreateVisible] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createSlug, setCreateSlug] = useState("");
  const [createDescription, setCreateDescription] = useState("");
  const [creating, setCreating] = useState(false);

  const load = useCallback(async (force = false) => {
    const requestedActor = user?.user_id;
    setRepositories({ state: "unavailable", data: null });
    setDashboard({ state: "unavailable", data: null });
    setApps([]);
    setError(null);
    const summary = await repositoryReads.dashboard();
    const fallback = summary.state === "fresh" ? null : await repositoryReads.list();
    const repos: Read<ListedRepository[]> = summary.state !== "unavailable" && (summary.state === "fresh" || fallback?.state === "unavailable") ? {
      state: summary.state,
      data: [...summary.data.parents.map(parent => ({ id: parent.id, name: parent.name, kind: "parent" })), ...summary.data.repos],
    } : fallback!;
    if (actor.current !== requestedActor) return;
    setRepositories(repos);
    setDashboard(summary);
    try {
      const next = await appsRepo.list({ projectId: selectedProjectId, force });
      if (actor.current === requestedActor) setApps(next);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Appsを読み込めませんでした");
    } finally {
      setLoading(false);
    }
  }, [selectedProjectId, user?.user_id]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  const handleRefresh = async () => {
    setRefreshing(true);
    await load(true);
    setRefreshing(false);
  };

  const handleCreate = async () => {
    const name = createName.trim();
    if (!name) return;
    setCreating(true);
    setError(null);
    try {
      const created = await appsRepo.create({
        name,
        slug: createSlug.trim() || undefined,
        description: createDescription.trim() || undefined,
        origin_project_id: selectedProjectId,
      });
      setApps((previous) => [created, ...previous.filter((item) => item.id !== created.id)]);
      setCreateVisible(false);
      setCreateName("");
      setCreateSlug("");
      setCreateDescription("");
      router.push({
        pathname: "/(tabs)/apps/[appId]",
        params: { appId: created.id, projectId: selectedProjectId ?? "" },
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Appを作成できませんでした");
    } finally {
      setCreating(false);
    }
  };

  return (
    <View style={styles.container}>
      <ScreenHeader
        title="Apps"
        subtitle={selectedProjectId ? "選択中 Project の App" : "App の概要・実行状況・関連"}
      />
      {!online ? (
        <Text style={styles.offlineBanner}>オフライン: 最終同期時点の Apps を表示しています（変更不可）</Text>
      ) : null}
      {error ? <Text style={styles.error}>{error}</Text> : null}
      {loading && apps.length === 0 ? (
        <View style={styles.centered}>
          <ActivityIndicator size="large" color="#89b4fa" />
        </View>
      ) : (
        <FlatList
          data={filter === "all" || filter === "app" ? apps.filter(app => !repositories.data?.some(repo => repo.app_id === app.id)) : []}
          keyExtractor={(item) => item.id}
          contentContainerStyle={apps.length === 0 ? styles.emptyContent : styles.listContent}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={handleRefresh}
              tintColor="#89b4fa"
            />
          }
          renderItem={({ item }) => (
            <AppListItem
              app={item}
              onPress={() =>
                router.push({
                  pathname: "/(tabs)/apps/[appId]",
                  params: { appId: item.id, projectId: selectedProjectId ?? "" },
                })
              }
            />
          )}
          ListHeaderComponent={<View>
            <Text style={styles.emptyTitle}>リポジトリ</Text>
            <Text style={styles.cardMeta}>{repositories.state === "fresh" ? "最新" : repositories.state === "cached" ? "キャッシュ" : "リポジトリを取得できません"}</Text>
            {canRegister ? <View style={{ flexDirection: "row" }}><Button onPress={() => setRegisterKind("external")}>リポジトリを足す</Button><Button onPress={() => setRegisterKind("parent")}>親フォルダを足す</Button></View> : null}
            <View style={{ flexDirection: "row", flexWrap: "wrap" }}>
              {([['all', 'すべて'], ['app', 'AoiTalk の App'], ['external', '外'], ['parent', '親フォルダ']] as const).map(([value, title]) => <Button key={value} mode={filter === value ? "contained" : "text"} onPress={() => setFilter(value)}>{title}</Button>)}
            </View>
            {repositories.data?.filter((repo) => filter === "all" || (filter === "parent" ? !!repo.parent_id || repo.kind === "parent" : filter === "app" ? !!repo.app_id : !repo.app_id && !repo.parent_id && repo.kind !== "parent")).map((repo) => <RepositoryCard key={repo.id} name={repo.name} kind={repo.parent_id ? "parent" : repo.kind} work={dashboard.data?.repos.find((item) => item.id === repo.id) ?? null} onPress={() => router.push({ pathname: "/(tabs)/apps/repository/[repositoryId]", params: { repositoryId: repo.id } })} />)}
            {repositories.data?.filter(repo => repo.kind === "parent").map(repo => <Button key={`scan-${repo.id}`} disabled={!canRegister || repositories.state !== "fresh" || creating} onPress={() => { setCreating(true); void repositoryReads.rescan(repo.id).then(() => load(true)).catch(e => setError(e instanceof Error ? e.message : "再走査に失敗しました")).finally(() => setCreating(false)); }}>{repo.name} を再走査</Button>)}
            <Text style={styles.emptyTitle}>利用できる App</Text>
          </View>}
          ListEmptyComponent={
            <View style={styles.empty}>
              <Icon source="application-brackets-outline" size={42} color={workspacePalette.dim} />
              <Text style={styles.emptyTitle}>Appsはまだありません</Text>
              <Text style={styles.emptyText}>
                App を作成すると、Project・Task・Chatとの関係と実行状況をここで確認できます。
              </Text>
            </View>
          }
        />
      )}
      {isAuthenticated && online ? (
        <FAB
          icon="plus"
          label="Appを作成"
          color={workspacePalette.background}
          style={styles.fab}
          onPress={() => setCreateVisible(true)}
          accessibilityLabel="Appを作成"
        />
      ) : null}
      <Portal>
        <Dialog visible={registerKind !== null} onDismiss={() => setRegisterKind(null)}>
          <Dialog.Title>{registerKind === "parent" ? "親フォルダを登録" : "リポジトリを登録"}</Dialog.Title>
          <Dialog.Content><TextInput label="サーバー上の絶対パス" value={registerPath} onChangeText={setRegisterPath} /></Dialog.Content>
          <Dialog.Actions><Button onPress={() => setRegisterKind(null)}>キャンセル</Button><Button disabled={!canRegister || repositories.state !== "fresh" || !registerPath.trim() || creating} onPress={() => { if (!registerKind) return; setCreating(true); void repositoryReads.create({ kind: registerKind, path: registerPath.trim() }).then(async () => { setRegisterKind(null); setRegisterPath(""); await load(true); }).catch((e) => setError(e instanceof Error ? e.message : "登録に失敗しました")).finally(() => setCreating(false)); }}>登録</Button></Dialog.Actions>
        </Dialog>
        <Dialog visible={createVisible} onDismiss={() => !creating && setCreateVisible(false)}>
          <Dialog.Title>Appを作成</Dialog.Title>
          <Dialog.Content>
            <TextInput
              label="名前"
              value={createName}
              onChangeText={setCreateName}
              mode="outlined"
              autoFocus
              style={styles.dialogInput}
            />
            <TextInput
              label="Slug（任意）"
              value={createSlug}
              onChangeText={setCreateSlug}
              mode="outlined"
              autoCapitalize="none"
              style={styles.dialogInput}
            />
            <TextInput
              label="説明（任意）"
              value={createDescription}
              onChangeText={setCreateDescription}
              mode="outlined"
              multiline
              style={styles.dialogInput}
            />
          </Dialog.Content>
          <Dialog.Actions>
            <Button onPress={() => setCreateVisible(false)} disabled={creating}>キャンセル</Button>
            <Button onPress={() => void handleCreate()} loading={creating} disabled={!createName.trim() || creating}>
              作成
            </Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: BACKGROUND },
  centered: { flex: 1, justifyContent: "center", alignItems: "center" },
  listContent: { paddingHorizontal: 8, paddingTop: 6, paddingBottom: 88 },
  emptyContent: { flexGrow: 1, justifyContent: "center", padding: 24 },
  card: { backgroundColor: SURFACE, borderRadius: 8, marginBottom: 4, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: workspacePalette.border },
  cardTouchable: { alignSelf: "stretch", borderRadius: 8, overflow: "hidden" },
  cardRow: { minWidth: 0, flexDirection: "row", alignItems: "center", paddingHorizontal: 12, paddingVertical: 12 },
  iconCircle: { width: 42, height: 42, flexShrink: 0, borderRadius: 21, backgroundColor: workspacePalette.raised, justifyContent: "center", alignItems: "center", marginRight: 10 },
  cardCopy: { flex: 1, minWidth: 0, alignItems: "stretch" },
  cardTitle: { width: "100%", minWidth: 0, flexShrink: 1, color: TEXT, fontWeight: "700", fontSize: 16 },
  cardSlug: { width: "100%", minWidth: 0, flexShrink: 1, color: MUTED, fontSize: 12, marginTop: 2 },
  cardMeta: { width: "100%", minWidth: 0, flexShrink: 1, color: MUTED, fontSize: 12, marginTop: 2 },
  cardDescription: { width: "100%", minWidth: 0, flexShrink: 1, color: workspacePalette.secondary, fontSize: 13, marginTop: 5 },
  cardRelated: { width: "100%", minWidth: 0, flexShrink: 1, color: "#89b4fa", fontSize: 12, marginTop: 5 },
  empty: { alignItems: "center", gap: 8 },
  emptyTitle: { color: TEXT, fontSize: 18, fontWeight: "700", marginTop: 8 },
  emptyText: { color: MUTED, textAlign: "center", lineHeight: 20 },
  error: { color: "#f38ba8", paddingHorizontal: 16, paddingTop: 8 },
  offlineBanner: { color: "#f9e2af", backgroundColor: "#3b3341", paddingHorizontal: 16, paddingVertical: 8, fontSize: 12 },
  fab: { position: "absolute", right: 16, bottom: 20, backgroundColor: "#89b4fa" },
  dialogInput: { marginBottom: 10 },
});
