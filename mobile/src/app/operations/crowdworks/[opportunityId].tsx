import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, ScrollView, StyleSheet, View } from "react-native";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Button, Text } from "react-native-paper";
import { useAuth } from "../../../contexts/AuthContext";
import { ScreenHeader } from "../../../components/screen-header";
import { useOperations } from "../../../features/operations/use-operations";
import {
  BlockingPanel,
  ConditionsPanel,
  ConfirmationForm,
  SummaryPanel,
} from "../../../features/operations/crowdworks-fulfillment-panels";
import {
  EMPTY_FORM,
  buildConfirmationRequest,
  formFromConfirmation,
  resumeNotice,
  type FulfillmentForm,
} from "../../../features/operations/crowdworks-fulfillment";
import { getConfiguredApiServerFingerprint, isApiHttpError } from "../../../lib/api-client";
import { goBackOrReplace } from "../../../lib/navigation";
import { confirmationErrorMessage, crowdworksFulfillmentApi } from "../../../lib/crowdworks-fulfillment-api";

/**
 * 受注案件の開始前確認。オンラインの live read で、止めている理由と条件を表示し、
 * 人にしか確認できない前提（顧客素材の受領・本人確認書類・契約上の納期）を直接 POST で記録する。
 * 永続化・オフライン読取・outbox は使わず、送信は二重に走らせず、失敗しても入力を保持する。
 */
export default function CrowdWorksFulfillmentDetail() {
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { user } = useAuth();
  const params = useLocalSearchParams<{ opportunityId?: string | string[] }>();
  const opportunityId = (Array.isArray(params.opportunityId) ? params.opportunityId[0] : params.opportunityId) ?? "";
  const scope = `${user?.user_id ?? ""}:crowdworks-fulfillment:${opportunityId}`;

  const loader = useCallback(async (server: string, signal: AbortSignal) => {
    try {
      return { server, notFound: false as const, status: await crowdworksFulfillmentApi.get(server, opportunityId, signal) };
    } catch (error) {
      // 404 は「その案件は無い／見えない」というサーバーの答え。通信失敗とは区別する。
      if (isApiHttpError(error) && error.status === 404) return { server, notFound: true as const, status: null };
      throw error;
    }
  }, [opportunityId]);
  const { data, error, loading, refresh } = useOperations(scope, loader);

  const [form, setForm] = useState<FulfillmentForm | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [submitError, setSubmitError] = useState("");
  const dirty = useRef(false);
  const inFlight = useRef(false);
  const epoch = useRef(0);
  const formScope = useRef(scope);

  // 画面の focus/blur と案件・アカウントの切替で、遅れて届いた送信結果を捨てる。
  useFocusEffect(useCallback(() => {
    ++epoch.current;
    setBusy(false);
    if (formScope.current !== scope) {
      formScope.current = scope;
      dirty.current = false;
      setForm(null); setNotice(""); setSubmitError("");
    }
    return () => { ++epoch.current; };
  }, [scope]));

  // 初回の読込と、記録成功後の再読込では、サーバーに記録された確認を初期値にする。編集中の入力は上書きしない。
  useEffect(() => {
    if (data?.status && !dirty.current) setForm(formFromConfirmation(data.status.confirmation));
  }, [data]);

  const change = (patch: Partial<FulfillmentForm>) => {
    dirty.current = true;
    setNotice(""); setSubmitError("");
    setForm(current => ({ ...(current ?? EMPTY_FORM), ...patch }));
  };

  const submit = async () => {
    if (inFlight.current || !form || !data?.status) return;
    const built = buildConfirmationRequest(form);
    if (!built.ok) { setSubmitError(built.message); setNotice(""); return; }
    inFlight.current = true;
    const version = epoch.current;
    setBusy(true); setNotice(""); setSubmitError("");
    try {
      const server = await getConfiguredApiServerFingerprint();
      if (server !== data.server) {
        setSubmitError("接続先が変わりました。再読み込みしてから記録してください。入力は保持しています。");
        return;
      }
      const result = await crowdworksFulfillmentApi.confirm(server, opportunityId, built.request);
      if (version !== epoch.current) return;
      dirty.current = false;
      setNotice(resumeNotice(result.resumed === true));
      void refresh();
    } catch (failure) {
      if (version === epoch.current) setSubmitError(confirmationErrorMessage(failure));
    } finally {
      inFlight.current = false;
      if (version === epoch.current) setBusy(false);
    }
  };

  const status = data?.status ?? null;
  const active = status?.status === "contract_accepted";
  const archive = () => Alert.alert(status?.status === "archived" ? "案件を復元" : "案件をアーカイブ", "外部への送信は行いません。", [
    { text: "キャンセル", style: "cancel" },
    { text: status?.status === "archived" ? "復元" : "アーカイブ", onPress: () => void (async () => {
      if (!data?.server || inFlight.current) return;
      inFlight.current = true;
      setBusy(true);
      try {
        const server = await getConfiguredApiServerFingerprint();
        if (server !== data.server) throw new Error("接続先が変更されました");
        await crowdworksFulfillmentApi.setArchived(server, opportunityId, status?.status !== "archived");
        goBackOrReplace(router, "/operations/crowdworks");
      } catch {
        setSubmitError("アーカイブできませんでした。進行中の受注後 Job を中止してから再試行してください。");
      } finally {
        inFlight.current = false;
        setBusy(false);
      }
    })() },
  ]);
  return <View style={styles.screen}>
    <ScreenHeader title="受注案件の確認" onBack={() => goBackOrReplace(router, "/operations/crowdworks")} />
    <ScrollView contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + 24 }]} keyboardShouldPersistTaps="handled">
      {!opportunityId ? <Text accessibilityRole="alert" style={styles.error}>案件 ID がありません。</Text> : null}
      {loading && !data && !error ? <Text style={styles.muted} testID="cw-loading">開始前確認を読み込み中…</Text> : null}
      {error ? <View style={styles.errorBox}>
        <Text accessibilityRole="alert" style={styles.error} testID="cw-load-error">{error}</Text>
        <Button testID="cw-retry" accessibilityLabel="開始前確認を再読み込み" onPress={() => void refresh()}>再読み込み</Button>
      </View> : null}
      {data?.notFound ? <Text accessibilityRole="alert" style={styles.error} testID="cw-not-found">案件が見つかりません。一覧から選び直してください。</Text> : null}
      {status ? <>
        <SummaryPanel status={status} />
        <Button testID="cw-archive" disabled={busy} onPress={archive}>{status.status === "archived" ? "復元" : "アーカイブ"}</Button>
        <BlockingPanel blocking={status.blocking ?? []} evaluated={Boolean(status.conditions)} />
        {status.conditions ? <ConditionsPanel conditions={status.conditions} /> : null}
      </> : null}
      {form && status ? <ConfirmationForm
        form={form}
        onChange={change}
        onSubmit={() => void submit()}
        busy={busy}
        disabledReason={active ? null : "この案件は受注済みの状態ではないため、確認を記録できません。"}
        notice={notice}
        error={submitError}
      /> : null}
      {!form || !status ? <>
        {notice ? <Text accessibilityRole="alert" style={styles.ok} testID="cw-notice">{notice}</Text> : null}
        {submitError ? <Text accessibilityRole="alert" style={styles.error} testID="cw-error">{submitError}</Text> : null}
      </> : null}
      <Button testID="cw-refresh" accessibilityLabel="開始前確認を更新" disabled={busy} onPress={() => void refresh()}>更新</Button>
    </ScrollView>
  </View>;
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#11111b" },
  content: { padding: 16, gap: 12 },
  errorBox: { gap: 4 },
  muted: { color: "#a6adc8" },
  ok: { color: "#a6e3a1" },
  error: { color: "#f38ba8" },
});
