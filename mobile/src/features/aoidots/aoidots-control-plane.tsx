import React, { useCallback, useRef, useState } from "react";
import { AppState, Pressable, StyleSheet, View } from "react-native";
import { useFocusEffect } from "expo-router";
import { Text } from "react-native-paper";
import { fetchApi } from "../../lib/api-client";
import type { OrgSettingsResponse, PriorityLedgerEntry } from "../../lib/agents-api";
import { providerState } from "../operations/temporary-model-priority-form";
import type { components } from "../../types/api-types.gen";

// 個人版だけの経路の項目は共有のAPI仕様に載せないので、型はここで持つ。
type PersonalRoute = { adult_routing_enabled?: boolean | null };
type ControlPlane = components["schemas"]["AoidotsControlPlaneOut"] & PersonalRoute;
type ControlPlanePatch = Partial<components["schemas"]["AoidotsControlPlanePatch"] & { adult_routing_enabled?: boolean }>;
type RuntimeState = ControlPlane["runtime"]["state"];
type Control = "mode" | "adultRouting" | "harness" | "model";
type Team = NonNullable<OrgSettingsResponse["settings"]>["job_team"];
type DisplayState = {
  mode: ControlPlane["mode"];
  canUpdate: boolean;
  adultRoutingEnabled: boolean | null;
  pausedHarnesses: string[] | null;
  pausableHarnesses: string[];
};

const runtimeStates: readonly RuntimeState[] = ["idle", "starting", "ready", "busy", "unavailable"];
const routeStates: Record<string, string> = {
  server_error: "サーバーエラー", cooldown: "クールタイム",
  quota_exhausted: "枠切れ", provider_authentication_required: "未ログイン", free_cloud_key_not_configured: "キーなし",
  metered_billing_disabled: "課金未許可", api_billing_policy: "課金条件外", gemini_free_unavailable: "無料枠を利用不可",
};

function parseState(value: ControlPlane): DisplayState {
  if ((value?.mode !== "cloud" && value?.mode !== "local")
      || typeof value.can_update !== "boolean" || !runtimeStates.includes(value.runtime?.state)) {
    throw new Error("モードの状態を読み取れませんでした");
  }
  return {
    mode: value.mode,
    canUpdate: value.can_update,
    adultRoutingEnabled: typeof value.adult_routing_enabled === "boolean" ? value.adult_routing_enabled : null,
    pausedHarnesses: Array.isArray(value.paused_harnesses) ? value.paused_harnesses : null,
    pausableHarnesses: Array.isArray(value.pausable_harnesses) ? value.pausable_harnesses : [],
  };
}

function ModeSwitch({ testID, label, checked, disabled, busy, onPress }: {
  testID: string;
  label: string;
  checked: boolean;
  disabled: boolean;
  busy: boolean;
  onPress: () => void;
}) {
  return (
    <Pressable
      testID={testID}
      accessibilityRole="switch"
      accessibilityLabel={label}
      accessibilityState={{ checked, disabled, busy }}
      disabled={disabled}
      onPress={onPress}
      style={[styles.switchButton, disabled && styles.disabled]}
    >
      <Text style={styles.text}>{label}</Text>
      <View style={[styles.track, checked && styles.checkedTrack]}>
        <View style={styles.thumb} />
      </View>
    </Pressable>
  );
}

export function AoiDotsControlPlane({ online, variant = "modes" }: { online: boolean; variant?: "modes" | "harnesses" }) {
  const [state, setState] = useState<DisplayState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<Control | null>(null);
  const [panel, setPanel] = useState("");
  const [team, setTeam] = useState<Team>();
  const live = useRef(false);
  const revision = useRef(0);
  const savingRef = useRef<Control | null>(null);
  const foreground = useRef(true);
  const refresh = useCallback(async () => {
    if (!live.current || !foreground.current || savingRef.current) return;
    const current = ++revision.current;
    try {
      const next = parseState(await fetchApi<ControlPlane>("/api/aoidots/control-plane"));
      if (live.current && current === revision.current) { setState(next); setError(null); }
    } catch {
      if (live.current && current === revision.current) { setState(null); setError("モードを取得できません。再取得してください。"); }
    }
  }, []);
  useFocusEffect(useCallback(() => {
    setState(null);
    setError(null);
    setSaving(savingRef.current);
    if (!online) return;
    live.current = true;
    foreground.current = AppState.currentState === "active";
    void refresh();
    const timer = setInterval(() => void refresh(), 10000);
    const subscription = AppState.addEventListener("change", (next) => {
      foreground.current = next === "active";
      if (foreground.current) void refresh();
      else { revision.current++; setState(null); }
    });
    return () => { live.current = false; revision.current++; clearInterval(timer); subscription.remove(); };
  }, [online, refresh]));
  const visible = online && !!state?.canUpdate && !!panel;
  useFocusEffect(useCallback(() => {
    setTeam(undefined);
    if (!visible) return;
    let active = true;
    fetchApi<OrgSettingsResponse>("/api/settings?section=models").then(result => {
      if (active) setTeam(result.settings?.job_team);
    }).catch(() => { if (active) { setState(null); setError("設定を取得できません。"); } });
    return () => { active = false; };
  }, [visible]));
  const save = async (control: Control, patch: ControlPlanePatch | string[]) => {
    if (!state?.canUpdate || !online || !live.current || !foreground.current || savingRef.current) return;
    savingRef.current = control;
    const current = ++revision.current;
    setSaving(control);
    setError(null);
    try {
      if (Array.isArray(patch)) {
        const result = await fetchApi<{ success: boolean }>("/api/settings", {
          method: "PATCH",
          body: JSON.stringify({ key: "agent_jobs.team", persist: true,
            value: { disabled_models: patch, expected_disabled_models: team?.disabled_models } }),
        });
        if (!result.success) throw new Error();
        if (live.current && foreground.current && current === revision.current)
          setTeam(previous => previous && { ...previous, disabled_models: patch });
        return;
      }
      const next = parseState(await fetchApi<ControlPlane>("/api/aoidots/control-plane", {
        method: "PATCH",
        body: JSON.stringify(patch),
      }));
      if (control === "adultRouting" && next.adultRoutingEnabled === null) throw new Error("成人向けルーティングの状態を読み取れませんでした");
      if (control === "harness" && next.pausedHarnesses === null) throw new Error("実行手段の状態を読み取れませんでした");
      if (live.current && foreground.current && current === revision.current) setState(next);
    } catch {
      if (live.current && foreground.current && current === revision.current) { setState(null); setError("切り替え結果を確認できません。再取得してください。"); }
    } finally {
      savingRef.current = null;
      if (live.current) { setSaving(null); if (current !== revision.current) void refresh(); }
    }
  };
  const available = Boolean(online && state?.canUpdate && !saving);
  const adultRoutingEnabled = online ? state?.adultRoutingEnabled : null;
  const pausedHarnesses = state?.pausedHarnesses;
  const disabled = team?.disabled_models;
  const providers = new Map(team?.providers?.map(provider => [provider.id, provider]));
  const routes = new Map<string, PriorityLedgerEntry[]>();
  for (const row of team?.model_ledger ?? []) routes.set(row.model_id, [...routes.get(row.model_id) ?? [], row]);
  const states = new Map<string, string>();
  for (const { standard } of Object.values(team?.auto_routes ?? {})) {
    for (const row of standard ?? []) {
      const label = routeStates[row.exclusion ?? ""];
      if (row.ledger_id && label) states.set(row.ledger_id, label);
    }
  }
  function toggleHarness(id: string) {
    if (!pausedHarnesses) return;
    void save("harness", { paused_harnesses: pausedHarnesses.includes(id)
      ? pausedHarnesses.filter(item => item !== id) : [...pausedHarnesses, id] });
  }
  return (
    <View style={styles.container} testID="aoidots-control-plane">
      {online && state ? (
        <View style={styles.controls}>
          {variant === "modes" && <>
          <ModeSwitch
            testID="aoidots-mode-toggle"
            label="ローカル"
            checked={state.mode === "local"}
            disabled={!available}
            busy={saving === "mode"}
            onPress={() => void save("mode", { mode: state.mode === "cloud" ? "local" : "cloud" })}
          />
          {typeof adultRoutingEnabled === "boolean" && (
            <ModeSwitch
              testID="aoidots-adult-routing-toggle"
              label="NSFW"
              checked={adultRoutingEnabled}
              disabled={!available}
              busy={saving === "adultRouting"}
              onPress={() => void save("adultRouting", { adult_routing_enabled: !adultRoutingEnabled })}
            />
          )}
          </>}
          {variant === "harnesses" && pausedHarnesses && ["利用モデル", "プロバイダー"].map(title =>
            <Pressable key={title} accessibilityRole="button" accessibilityLabel={title} disabled={!!saving}
              accessibilityState={{ expanded: panel === title }} onPress={() => setPanel(panel === title ? "" : title)}>
              <Text style={styles.text}>{title} {panel === title ? "▴" : "▾"}</Text>
            </Pressable>)}
        </View>
      ) : !online || !error ? (
        <Text style={styles.text}>{online ? "モードを確認中…" : "モードはオフラインで確認できません"}</Text>
      ) : null}
      {online && state && pausedHarnesses && panel === "プロバイダー" && state.pausableHarnesses.map(id =>
        <View key={id}>
          <ModeSwitch testID={`aoidots-harness-${id}`} label={providers.get(id)?.label ?? id}
            checked={!pausedHarnesses.includes(id)} disabled={!available}
            busy={saving === "harness"} onPress={() => toggleHarness(id)} />
          <Text style={styles.detail}>{providerState(providers.get(id))}</Text>
        </View>)}
      {online && pausedHarnesses && panel === "利用モデル" && disabled && [...routes].map(([id, rows]) =>
        <View key={id}>
          <ModeSwitch testID={`aoidots-model-${id}`} label={team?.model_catalog?.[id]?.label ?? id}
            checked={!disabled.includes(id)} disabled={!available} busy={saving === "model"}
            onPress={() => void save("model", disabled.includes(id) ? disabled.filter(item => item !== id) : [...disabled, id])} />
          {rows.map(row => {
            const provider = providers.get(row.executor), credit = row.credit_allowance_status;
            const label = rows.some(other => other !== row && other.executor === row.executor) ? row.label : provider?.label ?? row.executor;
            const status = pausedHarnesses.includes(row.executor) ? "経路が無効" : row.status_label ?? (credit?.open === false
              ? credit.reason_label || "クレジット停止中" : states.get(row.id) ?? providerState(provider));
            return <Text key={row.id} style={styles.detail}>{label} · {status}</Text>;
          })}
        </View>)}
      {online && saving ? <Text accessibilityLiveRegion="polite" style={styles.detail}>切り替え中…</Text> : null}
      {online && state && !state.canUpdate ? <Text style={styles.detail}>切り替えには管理者権限が必要です。</Text> : null}
      {online && error ? <Pressable accessibilityRole="button" onPress={() => void refresh()}><Text accessibilityRole="alert" style={styles.error}>{error} 再取得</Text></Pressable> : null}
    </View>
  );
}
const styles = StyleSheet.create({
  container: { paddingHorizontal: 12, paddingVertical: 6, backgroundColor: "#262637" },
  controls: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 12 },
  switchButton: { flexDirection: "row", alignItems: "center", gap: 8, minHeight: 36, paddingHorizontal: 4 },
  disabled: { opacity: 0.5 },
  track: { width: 36, height: 20, borderRadius: 10, padding: 2, justifyContent: "center", backgroundColor: "#585b70" },
  checkedTrack: { alignItems: "flex-end", backgroundColor: "#89b4fa" },
  thumb: { width: 16, height: 16, borderRadius: 8, backgroundColor: "#fff" },
  text: { color: "#cdd6f4" },
  detail: { color: "#a6adc8", marginTop: 4 },
  error: { color: "#f38ba8", marginTop: 4 },
});
