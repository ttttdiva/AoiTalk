/**
 * 自宅PCの AoiTalk サーバーの状態確認・起動・停止。
 *
 * AoiTalk が停止中でも使えるよう、この画面はサーバーの API を通さずに
 * 自宅LANの電源エージェントか公開ポータルの起動制御へ接続する。
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, StyleSheet, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import {
  ActivityIndicator,
  Button,
  HelperText,
  Surface,
  Text,
  TextInput,
} from "react-native-paper";
import { ScreenHeader } from "../../../components/screen-header";
import { ScreenShell } from "../../../components/screen-primitives";
import { useAuth } from "../../../contexts/AuthContext";
import { goBackOrReplace } from "../../../lib/navigation";
import {
  authenticatePortal,
  getPortalAuthStatus,
  subscribePortalAuth,
} from "../../../lib/portal-auth";
import {
  describeServerPowerCode,
  describeServerPowerError,
  getPowerGatewayServiceUrl,
  getPowerServerFingerprint,
  normalizeLanAgentUrl,
  pairingForServer,
  pairLanAgent,
  readServerPowerSettings,
  releaseServerPowerHold,
  SERVER_POWER_ROUTE_LABELS,
  SERVER_POWER_STATE_LABELS,
  serverPower,
  updateServerPowerSettings,
  useServerPowerHoldStore,
  type LanPairing,
  type ServerPowerError,
  type ServerPowerRoutePreference,
  type ServerPowerState,
  type ServerPowerStatus,
} from "../../../lib/server-power";

type Operation = "read" | "start" | "stop" | "pair" | "portal" | "save";

const ROUTE_CHOICES: readonly { value: ServerPowerRoutePreference; label: string }[] = [
  { value: "auto", label: "自動" },
  { value: "lan", label: "自宅LAN" },
  { value: "external", label: "外部回線" },
];

const STATE_COLORS: Record<ServerPowerState, string> = {
  running: "#a6e3a1",
  starting: "#f9e2af",
  stopping: "#f9e2af",
  stopped: "#9399b2",
  error: "#f38ba8",
};

const PORTAL_STATUS_LABELS: Record<string, string> = {
  authenticated: "認証済み",
  reauth_required: "再認証が必要です",
  revoked: "連携が解除されています",
};

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

export default function ServerPowerScreen() {
  const router = useRouter();
  const { isAuthenticated, user } = useAuth();
  const isAdmin = isAuthenticated && user?.role === "admin";
  const hold = useServerPowerHoldStore((state) => state.hold);

  const [status, setStatus] = useState<ServerPowerStatus | null>(null);
  const [operation, setOperation] = useState<Operation | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [routeNote, setRouteNote] = useState("");
  const [checkedAt, setCheckedAt] = useState<number | null>(null);
  const [preference, setPreference] = useState<ServerPowerRoutePreference>("auto");
  const [pairing, setPairing] = useState<LanPairing | null>(null);
  const [lanUrl, setLanUrl] = useState("");
  const [pairingNote, setPairingNote] = useState("");
  const [serviceUrl, setServiceUrl] = useState("");
  const [portalStatus, setPortalStatus] = useState("signed_out");

  const running = useRef<AbortController | null>(null);
  const autoPaired = useRef(false);
  const adminRef = useRef(isAdmin);
  adminRef.current = isAdmin;

  const loadSettings = useCallback(async () => {
    const [settings, fingerprint, target] = await Promise.all([
      readServerPowerSettings(),
      getPowerServerFingerprint(),
      getPowerGatewayServiceUrl().catch(() => ""),
    ]);
    const current = pairingForServer(settings, fingerprint);
    setPreference(settings.route);
    setPairing(current);
    setLanUrl(current?.url ?? "");
    setServiceUrl(target);
    return current;
  }, []);

  const showStatus = useCallback((next: ServerPowerStatus) => {
    setStatus(next);
    setCheckedAt(Date.now());
  }, []);

  const refreshStatus = useCallback(async (signal: AbortSignal) => {
    const reading = await serverPower.read(signal);
    if (signal.aborted) return null;
    showStatus(reading.status);
    setRouteNote(
      reading.lanError && reading.lanError.code !== "lan_not_paired"
        ? `自宅LANを使えないため外部回線で確認しました: ${describeServerPowerError(reading.lanError)}`
        : "",
    );
    return reading.status;
  }, [showStatus]);

  /** 稼働中に開いたとき、管理者は自宅LANの登録を自動で最新にする。 */
  const autoPair = useCallback(async (signal: AbortSignal) => {
    if (!adminRef.current || autoPaired.current) return;
    autoPaired.current = true;
    try {
      const result = await pairLanAgent();
      if (signal.aborted) return;
      await loadSettings();
      setPairingNote(result.agentRunning ? "" : "PC の電源エージェントが待ち受けていません。PC で登録スクリプトを確認してください。");
    } catch (pairError) {
      if (!signal.aborted) setPairingNote(describeServerPowerError(pairError));
    }
  }, [loadSettings]);

  /** 同時に 1 つの操作だけを実行する。画面を離れたら読み戻しを打ち切る。 */
  const run = useCallback(async (
    kind: Operation,
    task: (signal: AbortSignal) => Promise<void>,
  ) => {
    if (running.current) return;
    const controller = new AbortController();
    running.current = controller;
    setOperation(kind);
    setError("");
    setNotice("");
    try {
      await task(controller.signal);
    } catch (taskError) {
      if (!controller.signal.aborted && !isAbort(taskError)) {
        setError(describeServerPowerError(taskError));
        const lanError = (taskError as { lanError?: ServerPowerError | null }).lanError;
        if (lanError && lanError.code !== "lan_not_paired") {
          setRouteNote(`自宅LAN: ${describeServerPowerError(lanError)}`);
        }
        if (kind === "read") setStatus(null);
        else await refreshStatus(controller.signal).catch(() => setStatus(null));
      }
    } finally {
      if (running.current === controller) {
        running.current = null;
        setOperation(null);
      }
    }
  }, [refreshStatus]);

  const read = useCallback(() => run("read", async (signal) => {
    await loadSettings();
    const current = await refreshStatus(signal);
    if (current?.state === "running") await autoPair(signal);
  }), [autoPair, loadSettings, refreshStatus, run]);

  useFocusEffect(useCallback(() => {
    autoPaired.current = false;
    void read();
    return () => {
      running.current?.abort();
      running.current = null;
      setOperation(null);
    };
  }, [read]));

  useEffect(() => {
    if (!serviceUrl) return undefined;
    setPortalStatus(getPortalAuthStatus(serviceUrl).status);
    const unsubscribe = subscribePortalAuth((next) => setPortalStatus(next.status), serviceUrl);
    return () => {
      void unsubscribe();
    };
  }, [serviceUrl]);

  const start = () => void run("start", async (signal) => {
    const result = await serverPower.start({ signal, onStatus: showStatus });
    showStatus(result);
    setNotice("AoiTalk の起動を確認しました。");
    await autoPair(signal);
  });

  const stop = () => void run("stop", async (signal) => {
    showStatus(await serverPower.stop({ signal, onStatus: showStatus }));
    setNotice("AoiTalk の停止を確認しました。起動するまで、このアプリの同期と自動接続を止めます。");
  });

  const confirmStop = () => {
    Alert.alert(
      "AoiTalk を停止しますか？",
      "PC の AoiTalk を通常の手順で終了します。処理中の作業がある場合は停止しません。PC の電源は切れません。\n\n停止中はこのアプリの同期を止め、未送信の変更は端末に保持します。",
      [
        { text: "キャンセル", style: "cancel" },
        { text: "停止する", style: "destructive", onPress: stop },
      ],
    );
  };

  const confirmRelease = () => {
    Alert.alert(
      "接続を再開しますか？",
      "停止中の扱いを解除して同期と自動接続を再開します。外部回線で接続すると、PC の AoiTalk が自動で起動することがあります。",
      [
        { text: "キャンセル", style: "cancel" },
        { text: "再開する", onPress: () => void releaseServerPowerHold().then(read) },
      ],
    );
  };

  const choosePreference = (value: ServerPowerRoutePreference) => void run("save", async (signal) => {
    await updateServerPowerSettings((current) => ({ ...current, route: value }));
    setPreference(value);
    setStatus(null);
    await refreshStatus(signal);
  });

  const saveLanUrl = () => void run("save", async (signal) => {
    if (!pairing) return;
    const url = normalizeLanAgentUrl(lanUrl);
    await updateServerPowerSettings((current) => ({
      ...current,
      lan: current.lan ? { ...current.lan, url, manual: true } : null,
    }));
    await loadSettings();
    setPairingNote("");
    await refreshStatus(signal);
  });

  const pairNow = () => void run("pair", async (signal) => {
    const result = await pairLanAgent({ resetUrl: true });
    await loadSettings();
    setPairingNote(result.agentRunning ? "" : "PC の電源エージェントが待ち受けていません。PC で登録スクリプトを確認してください。");
    setNotice("自宅LANの登録を更新しました。");
    await refreshStatus(signal);
  });

  const removePairing = () => void run("save", async (signal) => {
    await updateServerPowerSettings((current) => ({ ...current, lan: null }));
    autoPaired.current = true;
    await loadSettings();
    setPairingNote("");
    await refreshStatus(signal);
  });

  const authenticate = () => void run("portal", async (signal) => {
    await authenticatePortal({ target: serviceUrl, force: true });
    setPortalStatus(getPortalAuthStatus(serviceUrl).status);
    await refreshStatus(signal);
  });

  const busy = operation !== null;
  const state = status?.state ?? null;
  const canStart = !busy && (state === "stopped" || state === "error");
  const canStop = !busy && state === "running";
  const stateLabel = state
    ? SERVER_POWER_STATE_LABELS[state]
    : operation === "read" ? "確認中…" : "確認できません";
  const progress = operation === "start"
    ? "起動を待っています（最長約3分）…"
    : operation === "stop" ? "停止を確認しています…" : "";

  return (
    <ScreenShell
      scroll
      style={styles.container}
      contentContainerStyle={styles.content}
      header={(
        <ScreenHeader
          title="PCサーバーの起動・停止"
          onBack={() => goBackOrReplace(router, "/(tabs)/settings")}
        />
      )}
    >
      <Surface style={styles.card} elevation={0}>
        <View style={styles.stateRow} accessible accessibilityLiveRegion="polite" accessibilityLabel={`AoiTalk サーバー: ${stateLabel}`}>
          <View style={[styles.dot, { backgroundColor: state ? STATE_COLORS[state] : "#585b70" }]} />
          <Text style={styles.stateText} testID="server-power-state">{stateLabel}</Text>
          {busy ? <ActivityIndicator size="small" /> : null}
        </View>
        {status ? (
          <Text style={styles.muted}>
            経路: {SERVER_POWER_ROUTE_LABELS[status.route]}
            {checkedAt ? ` ・ ${new Date(checkedAt).toLocaleTimeString()} 確認` : ""}
          </Text>
        ) : null}
        {state === "error" && status?.errorCode ? (
          <HelperText type="error" visible style={styles.helper}>{describeServerPowerCode(status.errorCode)}</HelperText>
        ) : null}
        {routeNote ? <Text style={styles.muted}>{routeNote}</Text> : null}
        {progress ? <Text style={styles.warning}>{progress}</Text> : null}
        {notice ? <Text style={styles.success} accessibilityLiveRegion="polite">{notice}</Text> : null}
        {error ? (
          <HelperText type="error" visible style={styles.helper} accessibilityLiveRegion="polite">{error}</HelperText>
        ) : null}
        <View style={styles.actions}>
          <Button mode="contained" icon="play" onPress={start} disabled={!canStart} loading={operation === "start"} testID="server-power-start">起動</Button>
          <Button mode="contained-tonal" icon="stop" onPress={confirmStop} disabled={!canStop} loading={operation === "stop"} testID="server-power-stop">停止</Button>
          <Button mode="text" icon="refresh" onPress={() => void read()} disabled={busy} testID="server-power-refresh">状態を更新</Button>
        </View>
        {hold && !busy ? (
          <View style={styles.holdBox}>
            <Text style={styles.body}>このアプリから停止したため、同期と自動接続を止めています。</Text>
            <Button mode="outlined" compact onPress={confirmRelease} testID="server-power-release">接続を再開</Button>
          </View>
        ) : null}
      </Surface>

      <Surface style={styles.card} elevation={0}>
        <Text style={styles.cardTitle}>経路</Text>
        <View style={styles.actions}>
          {ROUTE_CHOICES.map((choice) => (
            <Button
              key={choice.value}
              mode={preference === choice.value ? "contained" : "outlined"}
              compact
              onPress={() => choosePreference(choice.value)}
              disabled={busy}
              accessibilityState={{ selected: preference === choice.value }}
              testID={`server-power-route-${choice.value}`}
            >
              {choice.label}
            </Button>
          ))}
        </View>
        <Text style={styles.muted}>
          自動は、自宅LANの電源エージェントに届けば自宅LAN、届かなければ外部回線を使います。起動と停止の依頼は別の経路へ送り直しません。
        </Text>
      </Surface>

      <Surface style={styles.card} elevation={0}>
        <Text style={styles.cardTitle}>自宅LAN</Text>
        {pairing ? (
          <>
            <TextInput
              mode="outlined"
              label="電源エージェントの接続先"
              value={lanUrl}
              onChangeText={setLanUrl}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="url"
              disabled={busy}
              testID="server-power-lan-url"
            />
            <Text style={styles.muted}>
              {new Date(pairing.pairedAt).toLocaleDateString()} に登録した鍵で署名して操作します。
            </Text>
          </>
        ) : (
          <Text style={styles.body}>未登録です。AoiTalk の稼働中に管理者でこの画面を開くと登録します。</Text>
        )}
        {pairingNote ? <Text style={styles.warning}>{pairingNote}</Text> : null}
        <View style={styles.actions}>
          {pairing && lanUrl.trim() !== pairing.url ? (
            <Button mode="contained" compact onPress={saveLanUrl} disabled={busy} testID="server-power-lan-save">接続先を保存</Button>
          ) : null}
          <Button mode="outlined" compact onPress={pairNow} disabled={busy || !isAdmin || state !== "running"} testID="server-power-pair">登録を更新</Button>
          {pairing ? (
            <Button mode="text" compact onPress={removePairing} disabled={busy} testID="server-power-unpair">登録を削除</Button>
          ) : null}
        </View>
        <Text style={styles.muted}>PC では一度だけ scripts\Register-AoiTalkPowerAgent.ps1 を実行します。</Text>
      </Surface>

      <Surface style={styles.card} elevation={0}>
        <Text style={styles.cardTitle}>外部回線</Text>
        <Text style={styles.body}>{serviceUrl || "接続設定のポータル URL を確認してください。"}</Text>
        <Text style={styles.muted}>ポータル認証: {PORTAL_STATUS_LABELS[portalStatus] ?? "未認証"}</Text>
        <View style={styles.actions}>
          <Button mode="outlined" compact onPress={authenticate} disabled={busy || !serviceUrl} testID="server-power-portal-auth">ポータル認証</Button>
          <Button mode="text" compact onPress={() => router.push("/(tabs)/settings/connection" as never)}>接続設定</Button>
        </View>
        <Text style={styles.muted}>起動と状態確認はポータル認証で行います。停止には管理者でのログインも必要です。</Text>
      </Surface>
    </ScreenShell>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#11111b" },
  content: { padding: 16, paddingBottom: 32, gap: 12 },
  card: { backgroundColor: "#1e1e2e", borderRadius: 12, padding: 16, gap: 8 },
  cardTitle: { color: "#cdd6f4", fontSize: 15, fontWeight: "700" },
  stateRow: { flexDirection: "row", alignItems: "center", gap: 10, minHeight: 32 },
  dot: { width: 14, height: 14, borderRadius: 7 },
  stateText: { color: "#cdd6f4", fontSize: 22, fontWeight: "700", flexShrink: 1 },
  body: { color: "#cdd6f4", fontSize: 13, lineHeight: 19 },
  muted: { color: "#a6adc8", fontSize: 12, lineHeight: 18 },
  warning: { color: "#f9e2af", fontSize: 13, lineHeight: 19 },
  success: { color: "#a6e3a1", fontSize: 13, lineHeight: 19 },
  helper: { paddingHorizontal: 0, fontSize: 13 },
  actions: { flexDirection: "row", flexWrap: "wrap", gap: 8, alignItems: "center" },
  holdBox: { borderTopWidth: 1, borderTopColor: "#313244", paddingTop: 10, gap: 8, alignItems: "flex-start" },
});
