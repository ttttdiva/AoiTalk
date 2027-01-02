import React, { useCallback, useState } from "react";
import { Pressable, ScrollView, StyleSheet, View } from "react-native";
import { useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Button, Text } from "react-native-paper";
import { useAuth } from "../../../contexts/AuthContext";
import { ScreenHeader } from "../../../components/screen-header";
import { useOperations } from "../../../features/operations/use-operations";
import { goBackOrReplace } from "../../../lib/navigation";
import { crowdworksFulfillmentApi, OPPORTUNITY_PAGE_SIZE, textOf } from "../../../lib/crowdworks-fulfillment-api";

/** 受注済みの CrowdWorks 案件。オンラインの live read だけで、取得失敗を空の一覧とは表示しない。 */
export default function CrowdWorksOpportunityList() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { user } = useAuth();
  const [page, setPage] = useState(0);
  const [archived, setArchived] = useState(false);
  const scope = `${user?.user_id ?? ""}:crowdworks-list:${archived}:${page}`;
  const loader = useCallback(async (server: string, signal: AbortSignal) => ({
    server,
    items: await crowdworksFulfillmentApi.listAccepted(server, page, signal, archived),
  }), [page, archived]);
  const { data, error, loading, refresh } = useOperations(scope, loader);
  const items = data?.items ?? [];
  return <View style={styles.screen}>
    <ScreenHeader title="受注案件" onBack={() => goBackOrReplace(router, "/operations")} />
    <ScrollView contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 24 }]}>
      <Text style={styles.note}>受注済みの案件です。制作の開始前確認で止まっている前提を、案件ごとに確認・記録できます。</Text>
      <Button testID="cw-list-archived" onPress={() => { setPage(0); setArchived(!archived); }}>{archived ? "通常の案件" : "アーカイブ済み"}</Button>
      {loading && !data && !error ? <Text style={styles.muted} testID="cw-list-loading">受注案件を読み込み中…</Text> : null}
      {error ? <View style={styles.errorBox}>
        <Text accessibilityRole="alert" style={styles.error} testID="cw-list-error">{error}</Text>
        <Button testID="cw-list-retry" accessibilityLabel="受注案件を再読み込み" onPress={() => void refresh()}>再読み込み</Button>
      </View> : null}
      {data && !items.length ? <Text style={styles.muted} testID="cw-list-empty">{page === 0 ? "受注済みの案件はありません。" : "このページに案件はありません。"}</Text> : null}
      {items.map(item => {
        const title = textOf(item.title) ?? "（無題の案件）";
        const stage = textOf(item.workflow_stage);
        const kind = textOf(item.worker_kind);
        const url = textOf(item.source_url);
        return <Pressable
          key={item.id}
          testID={`cw-opportunity-${item.id}`}
          accessibilityRole="button"
          accessibilityLabel={`${title} の確認を開く`}
          style={styles.card}
          onPress={() => router.push({ pathname: "/operations/crowdworks/[opportunityId]", params: { opportunityId: item.id } })}
        >
          <Text variant="titleMedium" style={styles.text}>{title}</Text>
          <Text style={styles.muted}>状態 {textOf(item.status) ?? "不明"}{stage ? ` · 段階 ${stage}` : ""}{kind ? ` · 種別 ${kind}` : ""}</Text>
          {url ? <Text style={styles.muted} numberOfLines={1}>{url}</Text> : null}
        </Pressable>;
      })}
      {page > 0 || items.length >= OPPORTUNITY_PAGE_SIZE ? <View style={styles.row}>
        <Button disabled={page === 0 || loading} onPress={() => setPage(page - 1)}>前へ</Button>
        <Text style={styles.text}>{page + 1}ページ</Text>
        <Button disabled={items.length < OPPORTUNITY_PAGE_SIZE || loading} onPress={() => setPage(page + 1)}>次へ</Button>
      </View> : null}
      <Button testID="cw-list-refresh" accessibilityLabel="受注案件を更新" onPress={() => void refresh()}>更新</Button>
    </ScrollView>
  </View>;
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#11111b" },
  content: { padding: 16, gap: 12 },
  note: { color: "#a6adc8" },
  card: { backgroundColor: "#313244", padding: 12, borderRadius: 8, gap: 4 },
  errorBox: { gap: 4 },
  row: { flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  text: { color: "#cdd6f4" },
  muted: { color: "#a6adc8" },
  error: { color: "#f38ba8" },
});
