import React, { useCallback, useEffect, useRef, useState } from "react";
import { ScrollView, StyleSheet, View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  Button,
  Dialog,
  Portal,
  Surface,
  Text,
  useTheme,
} from "react-native-paper";
import { randomUUID } from "expo-crypto";
import { ScreenHeader } from "../../../components/screen-header";
import { useAuth } from "../../../contexts/AuthContext";
import { goBackOrReplace } from "../../../lib/navigation";
import { getConfiguredApiServerFingerprint } from "../../../lib/api-client";
import {
  resourcesApi,
  type Hold,
} from "../../../features/resources/resources-api";
import {
  decodeId,
  elapsed,
  ends,
  formatSlots,
  stamp,
} from "../../../features/resources/resource-display";
import { ResourceCapacity, ResourceState, resourceColors } from "../../../features/resources/resource-components";
import { useResourceRead } from "../../../features/resources/use-resource-read";

export default function ResourceDetailScreen() {
  const router = useRouter();
  const theme = useTheme();
  const { user, authServerFingerprint } = useAuth();
  const id = decodeId(
    useLocalSearchParams<{ resourceId: string }>().resourceId,
  );
  const loader = useCallback(
    async (server: string, signal: AbortSignal) => {
      const [list, history] = await Promise.all([
        resourcesApi.list(server, signal),
        resourcesApi.history(server, id, signal),
      ]);
      return {
        resource: list.resources.find((r) => r.id === id),
        history,
        server,
      };
    },
    [id],
  );
  const { data, error, loading, refresh } = useResourceRead(
    `${authServerFingerprint ?? ""}:${user?.user_id ?? ""}:${user?.role ?? ""}:resource:${id}`,
    loader,
  );
  const [selection, setSelection] = useState<{ scope: string; hold: Hold } | null>(null);
  const scope = `${authServerFingerprint ?? ""}:${user?.user_id ?? ""}:${user?.role ?? ""}:${id}`;
  const selected = selection?.scope === scope && data ? selection.hold : null;
  const inFlight = useRef(false);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  useEffect(() => { setSelection(null); setActionError(""); }, [scope]);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [operationId, setOperationId] = useState("");
  const release = async () => {
    if (!selected || !data || inFlight.current || user?.role !== "admin") return;
    inFlight.current = true;
    const actionScope = scope;
    setBusy(true);
    setActionError("");
    try {
      if ((await getConfiguredApiServerFingerprint()) !== data.server || scopeRef.current !== actionScope)
        throw new Error("server changed");
      await resourcesApi.forceRelease(
        data.server,
        id,
        selected.hold_id,
        operationId,
      );
      if (scopeRef.current === actionScope) { setSelection(null); await refresh(); }
    } catch {
      if (scopeRef.current === actionScope) setActionError(
        "返却の結果を確認できません。再読み込みして状態を確認してください。同じ操作を再送できます。",
      );
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  const r = data?.resource;
  return (
    <View style={[styles.screen, { backgroundColor: theme.colors.background }]}>
      <ScreenHeader
        title={r?.name ?? "資源の詳細"}
        onBack={() => goBackOrReplace(router, "/operations/resources")}
      />
      <ScrollView contentContainerStyle={styles.content}>
        <Button textColor={resourceColors.link} onPress={() => void refresh()}>更新（自動更新 5 秒）</Button>
        {loading && !data && !error ? <Text>読み込み中…</Text> : null}
        {error ? (
          <>
            <Text accessibilityRole="alert">{error}</Text>
            <Button textColor={resourceColors.link} onPress={() => void refresh()}>再読み込み</Button>
          </>
        ) : null}
        {data && !r ? <Text>資源が見つかりません。</Text> : null}
        {r ? (
          <>
            <View style={styles.header}><Text variant="titleMedium" style={styles.name}>{r.name}</Text><ResourceState state={r.state} /></View>
            {r.subtitle ? <Text>{r.subtitle}</Text> : null}
            {r.capacity ? <Surface style={styles.card}><ResourceCapacity resource={r} /></Surface> : null}
            <Text variant="titleMedium">いまの占有</Text>
            {!r.holders.length ? <Text>空いています。</Text> : null}
            {r.holders.map((h) => (
              <Surface key={h.hold_id} style={styles.card}>
                <Text>
                  利用者 · {h.holder.name}
                  {h.holder.kind === "external" ? "（外部）" : ""}
                </Text>
                <Text>
                  対象 · {h.job?.title ?? "仕事なし"}
                  {h.task ? ` · ${h.task.title}` : ""}
                </Text>
                <Text>
                  工程 ·{" "}
                  {h.step
                    ? `${h.step.index}/${h.step.count} ${h.step.title}`
                    : "なし"}
                </Text>
                <Text>
                  取得 · {stamp(h.acquired_at)} · 保持 {elapsed(h.acquired_at)}
                </Text>
                <Text>最後の応答 · {stamp(h.last_heartbeat_at)}</Text>
                <Text>
                  上限 ·{" "}
                  {h.max_hold_seconds == null
                    ? "なし"
                    : `${Math.round(h.max_hold_seconds / 60)}分`}
                </Text>
                <Text>
                  区間 ·{" "}
                  {h.span === "session"
                    ? "区間を通しで保持（連続した画面操作）"
                    : "工程の間だけ"}
                </Text>
                {h.uses ? (
                  <Text>
                    使用量 · {formatSlots(h.uses.slots ?? 0)} 枠 {r.kind === "gpu" ? `· ${h.uses.vram_mb ?? 0} MB` : ""}
                  </Text>
                ) : null}
                {h.stale ? (
                  <Text accessibilityRole="alert">
                    止まっている占有の疑い ·{" "}
                    {h.stale_reason ?? "応答がありません"}
                  </Text>
                ) : null}
                {h.job ? (
                  <Button
                    textColor={resourceColors.link}
                    onPress={() =>
                      router.push({
                        pathname: "/operations/resources/job/[jobId]",
                        params: { jobId: h.job!.id },
                      })
                    }
                  >
                    Job を開く
                  </Button>
                ) : null}
                {user?.role === "admin" ? (
                  <Button
                    textColor="#f38ba8"
                    mode="outlined"
                    onPress={() => {
                      setOperationId(randomUUID());
                      setActionError("");
                      setSelection({ scope, hold: h });
                    }}
                  >
                    強制的に返す
                  </Button>
                ) : null}
              </Surface>
            ))}
            <Text variant="titleMedium">待ち行列</Text>
            {!r.queue.length ? <Text>待っている仕事はありません。</Text> : null}
            {r.queue.map((q) => (
              <Surface style={styles.card} key={`${q.position}:${q.waiter.id}`}>
                <Text>
                  {q.position}. {q.waiter.name} · {elapsed(q.requested_at)}
                </Text>
                <Text>
                  {q.job?.title} · {q.step?.title}
                </Text>
                <Text>
                  {q.reason_text}
                  {q.aged_priority ? " · 長く待っているため次に優先" : ""}
                </Text>
                {q.job ? (
                  <Button
                    textColor={resourceColors.link}
                    onPress={() =>
                      router.push({
                        pathname: "/operations/resources/job/[jobId]",
                        params: { jobId: q.job!.id },
                      })
                    }
                  >
                    Job を開く
                  </Button>
                ) : null}
              </Surface>
            ))}
            <Text variant="titleMedium">直近の利用（24 時間）</Text>
            {!data.history.length ? <Text>記録はありません。</Text> : null}
            {data.history.map((h) => (
              <Surface style={styles.card} key={h.hold_id}>
                <Text>
                  {stamp(h.acquired_at)} 〜 {stamp(h.released_at)}
                </Text>
                <Text>
                  {h.holder.name} · {h.job?.title} · {h.step?.title}
                </Text>
                <Text>
                  {Math.floor(h.held_seconds / 60)}分 · {h.released_at ? (ends[h.end] ?? h.end) : ((h.end as string) === "confirming" ? ends.confirming : "使用中")}
                </Text>
              </Surface>
            ))}
          </>
        ) : null}
      </ScrollView>
      <Portal>
        <Dialog
          visible={!!selected}
          onDismiss={() => {
            if (!busy) setSelection(null);
          }}
        >
          <Dialog.Title>強制的に返しますか</Dialog.Title>
          <Dialog.Content>
            <Text>
              {selected?.holder.name} の「{selected?.job?.title ?? "仕事なし"}
              」の {selected?.step?.title ?? "工程なし"} の占有を返します。
            </Text>
            <Text>
              工程は再試行の待ちに戻ります。実際の使用終了を確認してから返却されます。
            </Text>
            {actionError ? (
              <Text accessibilityRole="alert">{actionError}</Text>
            ) : null}
          </Dialog.Content>
          <Dialog.Actions>
            <Button disabled={busy} onPress={() => setSelection(null)}>
              キャンセル
            </Button>
            <Button disabled={busy} onPress={() => void release()}>
              強制的に返す
            </Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </View>
  );
}
const styles = StyleSheet.create({
  screen: { flex: 1 },
  content: { padding: 16, gap: 10 },
  card: { padding: 12, borderRadius: 8, gap: 5, backgroundColor: resourceColors.card },
  header: { flexDirection: "row", alignItems: "center", gap: 8 },
  name: { flex: 1, color: resourceColors.text },
});
