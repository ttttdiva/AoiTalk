import { workspacePalette } from "../../../../components/workspace-palette";
import React, { useCallback, useRef, useState } from "react";
import { Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { Button } from "react-native-paper";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import {
  repositoryReads,
  type RepositoryWork,
  type Overview,
  type ExternalWork,
  type Read,
} from "../../../../repositories/repository-reads";
import { useAuth } from "../../../../contexts/AuthContext";
import { useNetworkStore } from "../../../../stores/network";
const labels: Record<string, string> = {
  working: "作業中",
  implemented: "実装済み",
  awaiting_integration: "反映待ち",
  awaiting_cleanup: "片付け待ち",
  done: "完了",
  completed: "完了",
  research_only: "調査のみ",
  no_change: "変更不要",
  cancelled: "中止",
};
const label = (state: string | null | undefined) =>
  state ? (labels[state] ?? state) : "状態未取得";
const tabs = [
  "概要",
  "タスクと作業",
  "外の作業",
  "ブランチ・worktree",
  "ログ・実行",
  "ドキュメント",
] as const;
type Tab = (typeof tabs)[number];
const colors: Record<string, string> = {
  working: "#89b4fa",
  implemented: "#94e2d5",
  awaiting_integration: "#f9e2af",
  awaiting_cleanup: "#cba6f7",
  done: "#a6e3a1",
  completed: "#a6e3a1",
  research_only: "#89dceb",
  no_change: workspacePalette.secondary,
  cancelled: "#f38ba8",
};
function State({ value }: { value: string | null | undefined }) {
  return (
    <Text
      style={{ color: colors[value ?? ""] ?? workspacePalette.muted, fontWeight: "700" }}
    >
      {label(value)}
    </Text>
  );
}
export default function RepositoryDetail() {
  const { repositoryId } = useLocalSearchParams<{ repositoryId: string }>();
  const { user } = useAuth();
  return <RepositoryDetailBody key={`${user?.user_id ?? ""}:${repositoryId ?? ""}`} repositoryId={repositoryId} />;
}
function RepositoryDetailBody({ repositoryId }: { repositoryId: string }) {
  const router = useRouter();
  const online = useNetworkStore((state) => state.connected ?? state.online);
  const [work, setWork] = useState<Read<RepositoryWork>>({
    state: "unavailable",
    data: null,
  });
  const [overview, setOverview] = useState<Read<Overview>>({
    state: "unavailable",
    data: null,
  });
  const [external, setExternal] = useState<Read<ExternalWork[]>>({
    state: "unavailable",
    data: null,
  });
  const [branches, setBranches] = useState<Read<ExternalWork[]>>({ state: "unavailable", data: null });
  const generation = useRef(0);
  const documentGeneration = useRef(0);
  const active = useRef(false);
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [tab, setTab] = useState<Tab>("概要");
  const load = useCallback(async () => {
    if (!repositoryId) return;
    const request = ++generation.current;
    const [w, o, e, b] = await Promise.all([
      repositoryReads.work(repositoryId),
      repositoryReads.overview(repositoryId),
      repositoryReads.external(repositoryId),
      repositoryReads.branches(repositoryId),
    ]);
    if (!active.current || request !== generation.current) return;
    setBranches(b);
    setWork(w);
    setOverview(o);
    setExternal(e);
  }, [repositoryId]);
  useFocusEffect(
    useCallback(() => {
      active.current = true;
      void load();
      return () => { active.current = false; generation.current++; documentGeneration.current++; };
    }, [load]),
  );
  const act = async (
    id: string,
    action: "integrate" | "cleanup",
  ) => {
    if (busyRef.current || !online || !repositoryId) return;
    const item = external.data?.find((entry) => entry.id === id);
    if (
      external.state !== "fresh" ||
      !item ||
      item.primary ||
      item.target ||
      item.job_owned
    )
      return;
    const actionGeneration = generation.current;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await repositoryReads.externalAction(repositoryId, id, action);
      if (!active.current || actionGeneration !== generation.current) return;
      if (result.state === "awaiting_integration" || result.state === "awaiting_cleanup") {
        setError(JSON.stringify(result.operation_json ?? { state: result.state }));
      }
      await load();
    } catch (e) {
      if (!active.current || actionGeneration !== generation.current) return;
      setError(e instanceof Error ? e.message : "操作に失敗しました");
      await load();
    } finally {
      busyRef.current = false;
      if (active.current) setBusy(false);
    }
  };
  const open = async (path: string, kind: "document" | "log") => {
    const request = ++documentGeneration.current;
    setContent(null);
    const result = await repositoryReads.document(repositoryId, path, kind);
    if (!active.current || request !== documentGeneration.current) return;
    setContent(
      result.data
        ? `${path}\n${result.data.content}`
        : `${path}: 取得できません`,
    );
  };
  return (
    <ScrollView style={styles.page} contentContainerStyle={styles.body}>
      <Button onPress={() => router.back()}>リポジトリ一覧へ</Button>
      <Text style={styles.title}>{work.data?.name ?? "リポジトリ"}</Text>
      <Text style={styles.muted}>
        {work.state === "fresh"
          ? "最新"
          : work.state === "cached"
            ? "キャッシュ"
            : "作業情報を取得できません"}
      </Text>
      {error ? <Text style={styles.error}>{error}</Text> : null}
      <Button onPress={() => void load()}>更新</Button>
      {overview.data?.app_id ? (
        <Button
          onPress={() =>
            router.push({
              pathname: "/(tabs)/apps/[appId]",
              params: { appId: overview.data!.app_id! },
            })
          }
        >
          Appを利用・管理
        </Button>
      ) : null}
      {!online ? (
        <Text style={styles.error}>オフラインでは反映・片付けできません</Text>
      ) : null}
      <ScrollView
        horizontal
        showsHorizontalScrollIndicator={false}
        style={styles.tabs}
      >
        {tabs.map((name) => (
          <Pressable
            key={name}
            accessibilityRole="button"
            accessibilityState={{ selected: tab === name }}
            onPress={() => setTab(name)}
            style={[styles.chip, tab === name && styles.selected]}
          >
            <Text style={styles.text}>{name}</Text>
          </Pressable>
        ))}
      </ScrollView>
      {tab === "概要" ? (
        <View>
          <Text style={styles.heading}>概要</Text>
          <Text style={styles.muted}>{work.data?.path}</Text>
          <Text style={styles.text}>
            統合先: {overview.data?.default_branch ?? "未取得"}
          </Text>
          <Text style={styles.text}>
            反映待ち {work.data?.counts.states.awaiting_integration ?? "—"} ·
            片付け待ち {work.data?.counts.states.awaiting_cleanup ?? "—"}
          </Text>
          <Text style={styles.muted}>
            概要:{" "}
            {overview.state === "fresh"
              ? "最新"
              : overview.state === "cached"
                ? "キャッシュ"
                : "取得できません"}
          </Text>
        </View>
      ) : null}
      {tab === "タスクと作業" ? (
        <View>
          {work.data?.items.map((item) => (
            <View style={styles.card} key={item.id}>
              <Text style={styles.text}>{item.title ?? item.id}</Text>
              {item.task_id ? (
                <Button
                  onPress={() =>
                    router.push({
                      pathname: "/(tabs)/tasks/[taskId]",
                      params: { taskId: item.task_id! },
                    })
                  }
                >
                  タスク詳細を開く
                </Button>
              ) : null}
              {item.jobs.map((job) => (
                <View key={job.id} style={styles.job}>
                  <Text style={styles.text}>
                    {job.title} · {job.agent_name ?? "担当未取得"}
                  </Text>
                  <State value={job.state} />
                  <Text style={styles.muted}>
                    ブランチ: {job.branch ?? "未取得"} / worktree:{" "}
                    {job.worktree ?? "未取得"}
                  </Text>
                  {job.diff ? (
                    <Text style={styles.muted}>変更: {job.diff}</Text>
                  ) : null}
                  {job.verification ? (
                    <Text style={styles.muted}>
                      検証:{" "}
                      {typeof job.verification === "string"
                        ? job.verification
                        : JSON.stringify(job.verification)}
                    </Text>
                  ) : null}
                  {job.reason ? (
                    <Text style={styles.error}>{job.reason}</Text>
                  ) : null}
                </View>
              ))}
            </View>
          ))}
          <Button onPress={() => router.push("/operations")}>Jobsを開く</Button>
        </View>
      ) : null}
      {tab === "ブランチ・worktree" ? (
        <View>
          <Text style={styles.muted}>{branches.state === "fresh" ? "最新" : branches.state === "cached" ? "キャッシュ" : "取得できません"}</Text>
          {branches.data?.map((item, index) => <View key={item.identity ?? `${item.branch}:${item.worktree}:${index}`} style={styles.card}>
            <Text style={styles.text}>{item.branch ?? "ブランチ未取得"}</Text>
            <Text style={styles.muted}>{[item.primary && "primary", item.target && "統合先", item.job_owned ? "Job所有" : !item.primary && !item.target && "外の作業"].filter(Boolean).join(" · ")}</Text>
            <Text style={styles.muted}>worktree: {item.worktree ?? "checkoutなし"} · {item.dirty == null ? "変更状態未取得" : item.dirty ? "未 commit の変更あり" : "変更なし"}</Text>
            <Text style={styles.muted}>作者: {item.author ?? "未取得"} · 最新commit: {item.sha ?? "未取得"} {item.commit_summary ?? ""}</Text>
            <Text style={styles.muted}>working差分: {item.diff_stat || "なし"}</Text>
            {item.committed_change ? <Text style={styles.muted}>committed差分: {item.committed_change.files} files +{item.committed_change.additions} -{item.committed_change.deletions} · ahead {item.committed_change.ahead} / behind {item.committed_change.behind}</Text> : <Text style={styles.muted}>committed差分: 未取得</Text>}
          </View>)}
        </View>
      ) : null}
      {tab === "外の作業" ? (
        <View>
          <Text style={styles.muted}>
            {external.state === "fresh"
              ? "最新"
              : external.state === "cached"
                ? "キャッシュ"
                : "取得できません"}
          </Text>
          {external.data?.filter(item => !item.primary && !item.target && !item.job_owned).map((item, index) => (
            <View
              key={item.id ?? item.identity ?? String(index)}
              style={styles.card}
            >
              <Text style={styles.text}>{item.branch ?? "ブランチ未取得"}</Text>
              <State value={item.state} />
              <Text style={styles.muted}>
                worktree: {item.worktree ?? "未取得"} ·{" "}
                {item.primary
                  ? "primary"
                  : item.target
                    ? "統合先"
                    : item.job_owned
                      ? "Job所有"
                      : "外の作業"}
              </Text>
              <Text style={styles.muted}>
                担当: {item.agent ?? item.author ?? "未取得"} ·{" "}
                {item.summary ?? item.commit_summary ?? ""}
              </Text>
              <Text style={styles.muted}>
                {item.diff_stat} {item.dirty ? "未 commit の変更あり" : ""}
              </Text>
              {item.verification ? (
                <Text style={styles.muted}>検証: {item.verification}</Text>
              ) : null}
              {item.operation_json ? (
                <Text style={styles.error}>
                  {JSON.stringify(item.operation_json)}
                </Text>
              ) : null}
              {item.task_id ? (
                <Button
                  onPress={() =>
                    router.push({
                      pathname: "/(tabs)/tasks/[taskId]",
                      params: { taskId: item.task_id! },
                    })
                  }
                >
                  タスク詳細を開く
                </Button>
              ) : null}
              {!item.primary &&
              !item.target &&
              !item.job_owned &&
              item.id &&
              (item.state === "awaiting_integration" ||
                item.state === "awaiting_cleanup") ? (
                <Button
                  disabled={!online || busy || external.state !== "fresh"}
                  onPress={() =>
                    void act(
                      item.id!,
                      item.state === "awaiting_integration"
                        ? "integrate"
                        : "cleanup",
                    )
                  }
                >
                  {item.state === "awaiting_integration"
                    ? "反映する"
                    : "片付ける"}
                </Button>
              ) : null}
            </View>
          ))}
        </View>
      ) : null}
      {tab === "ログ・実行" ? (
        <View>
          <Text style={styles.heading}>実行方法・共有資源</Text>
          {overview.data ? (
            <>
              <Text style={styles.text}>
                準備: {overview.data.config.commands.setup || "未設定"}
              </Text>
              <Text style={styles.text}>
                起動: {overview.data.config.commands.start || "未設定"}
              </Text>
              <Text style={styles.text}>
                検証: {overview.data.config.commands.verify || "未設定"}
              </Text>
              {overview.data.config.shared_resources.map((resource, i) => (
                <Text key={i} style={styles.muted}>
                  {resource.path} · {resource.use}
                </Text>
              ))}
            </>
          ) : (
            <Text style={styles.muted}>取得できません</Text>
          )}
          {overview.data?.logs.map((path) => (
            <Button key={path} onPress={() => void open(path, "log")}>
              {path}
            </Button>
          ))}
          <Button onPress={() => router.push("/operations")}>Jobsを開く</Button>
        </View>
      ) : null}
      {tab === "ドキュメント" ? (
        <View>
          {overview.data?.documents.map((path) => (
            <Button key={path} onPress={() => void open(path, "document")}>
              {path}
            </Button>
          ))}
        </View>
      ) : null}
      {content && (tab === "ドキュメント" || tab === "ログ・実行") ? (
        <Text selectable style={styles.text}>
          {content}
        </Text>
      ) : null}
    </ScrollView>
  );
}
const styles = StyleSheet.create({
  page: { flex: 1, backgroundColor: workspacePalette.background },
  body: { padding: 12, paddingBottom: 48 },
  title: { color: workspacePalette.text, fontSize: 20, fontWeight: "700" },
  heading: {
    color: workspacePalette.text,
    fontSize: 17,
    fontWeight: "700",
    marginVertical: 12,
  },
  tabs: { flexGrow: 0, marginVertical: 12 },
  chip: {
    borderColor: workspacePalette.border,
    borderWidth: 1,
    borderRadius: 18,
    paddingHorizontal: 12,
    paddingVertical: 7,
    marginRight: 6,
  },
  selected: { backgroundColor: workspacePalette.raised },
  job: { marginTop: 10 },
  card: {
    backgroundColor: workspacePalette.surface,
    borderRadius: 10,
    padding: 12,
    marginBottom: 8,
  },
  text: { color: workspacePalette.text },
  muted: { color: workspacePalette.muted, marginTop: 4 },
  error: { color: "#f38ba8", marginTop: 6 },
});
