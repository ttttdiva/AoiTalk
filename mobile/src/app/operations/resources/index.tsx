import React, { useCallback } from "react";
import { ScrollView, View, StyleSheet, Pressable } from "react-native";
import { useRouter } from "expo-router";
import { Button, Surface, Text, useTheme } from "react-native-paper";
import { ScreenHeader } from "../../../components/screen-header";
import { useAuth } from "../../../contexts/AuthContext";
import { goBackOrReplace } from "../../../lib/navigation";
import { resourcesApi } from "../../../features/resources/resources-api";
import {
  elapsed,
  kinds,
  stamp,
} from "../../../features/resources/resource-display";
import { ResourceCapacity, ResourceState, resourceColors } from "../../../features/resources/resource-components";
import { useResourceRead } from "../../../features/resources/use-resource-read";

export default function ResourceListScreen() {
  const router = useRouter();
  const theme = useTheme();
  const { user, authServerFingerprint } = useAuth();
  const loader = useCallback(
    (server: string, signal: AbortSignal) => resourcesApi.list(server, signal),
    [],
  );
  const { data, error, loading, refresh } = useResourceRead(
    `${authServerFingerprint ?? ""}:${user?.user_id ?? ""}:${user?.role ?? ""}:resources`,
    loader,
  );
  return (
    <View style={[styles.screen, { backgroundColor: theme.colors.background }]}>
      <ScreenHeader
        title="共有リソース"
        onBack={() => goBackOrReplace(router, "/operations")}
      />
      <ScrollView contentContainerStyle={styles.content}>
        <Text>
          自動更新 5 秒 {data ? `· ${stamp(data.generated_at)} 時点` : ""}
        </Text>
        <Button textColor={resourceColors.link} onPress={() => void refresh()}>更新</Button>
        {loading && !data && !error ? <Text>読み込み中…</Text> : null}
        {error ? (
          <>
            <Text accessibilityRole="alert">{error}</Text>
            <Button textColor={resourceColors.link} onPress={() => void refresh()}>再読み込み</Button>
          </>
        ) : null}
        {data ? (
          <Text>
            使用中 {data.summary.in_use} · 空き {data.summary.free} ·
            待っている仕事 {data.summary.waiting} · 止まっている疑い{" "}
            {data.summary.stale}
          </Text>
        ) : null}
        {data && !data.resources.length ? (
          <Text>資源はありません。</Text>
        ) : null}
        {data &&
          kinds.map((group) => (
            <View key={group.kind} style={styles.group}>
              <Text variant="titleSmall">
                {group.label} ·{" "}
                {data.resources.filter((r) => r.kind === group.kind).length}
              </Text>
              {data.resources
                .filter((r) => r.kind === group.kind)
                .map((r) => (
                  <Surface key={r.id} style={styles.card} elevation={1}>
                    <Pressable accessibilityRole="button" accessibilityLabel={`${r.name}の詳細を開く`} style={styles.header} onPress={() => router.push({ pathname: "/operations/resources/[resourceId]", params: { resourceId: r.id } })}>
                      <Text style={styles.name}>{r.name}</Text><ResourceState state={r.state} />
                    </Pressable>
                    {r.subtitle ? <Text style={styles.muted}>{r.subtitle}</Text> : null}
                    <ResourceCapacity resource={r} />
                    {r.holders.map((h) => (
                      <Text key={h.hold_id}>
                        {h.holder.name}
                        {h.holder.kind === "external" ? "（外部）" : ""} ·{" "}
                        {h.job?.title ?? "仕事なし"} ·{" "}
                        {h.step?.title ?? "工程なし"} · {elapsed(h.acquired_at)}
                        {h.span === "session" ? " · 区間を通しで保持" : ""}
                      </Text>
                    ))}
                    {r.holders
                      .filter((h) => h.job)
                      .map((h) => (
                        <Button
                          textColor={resourceColors.link}
                          key={`job:${h.hold_id}`}
                          onPress={() =>
                            router.push({
                              pathname: "/operations/resources/job/[jobId]",
                              params: { jobId: h.job!.id },
                            })
                          }
                        >
                          {h.job!.title} を開く
                        </Button>
                      ))}
                    {!r.holders.length && r.last_used ? (
                      <Text>
                        最後の利用 {stamp(r.last_used.ended_at)} ·{" "}
                        {r.last_used.holder_name}
                      </Text>
                    ) : null}
                    {r.queue.length ? <View style={styles.queue}><Text style={styles.muted}>待ち {r.queue.length}</Text>
                    {r.queue.slice(0, 2).map((q) => (
                      <View key={`${q.position}:${q.waiter.id}`} style={styles.queueRow}>
                        <Text style={styles.body}>{q.position}. {q.waiter.name} · {elapsed(q.requested_at)}</Text>
                        <Text style={styles.reason}>{q.reason_text}</Text>
                        {q.aged_priority ? <Text style={styles.reason}>長く待っているため次に優先</Text> : null}
                      </View>
                    ))}</View> : null}
                  </Surface>
                ))}
            </View>
          ))}
      </ScrollView>
    </View>
  );
}
const styles = StyleSheet.create({
  screen: { flex: 1 },
  content: { padding: 16, gap: 10 },
  group: { gap: 8, marginTop: 8 },
  card: { padding: 12, borderRadius: 8, gap: 5, backgroundColor: resourceColors.card },
  header: { minHeight: 44, flexDirection: "row", alignItems: "center", gap: 8 },
  name: { flex: 1, color: resourceColors.text, fontSize: 15, fontWeight: "700" },
  muted: { color: resourceColors.muted, fontSize: 12 }, body: { color: resourceColors.text, fontSize: 13 },
  queue: { borderTopWidth: 1, borderTopColor: "#45475a", marginTop: 3, paddingTop: 6, gap: 4 },
  queueRow: { gap: 1 }, reason: { color: resourceColors.yellow, fontSize: 12, marginLeft: 14 },
});
