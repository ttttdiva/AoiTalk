import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { Button, Switch, Text } from "react-native-paper";
import { aoidotsApi, type AoiDotsFastshSettings as Settings } from "../../lib/aoidots-api";

export function AoiDotsFastshSettings({ online }: { online: boolean }) {
  const [data, setData] = useState<Settings | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    if (!online) return () => { active = false; };
    setBusy(true); setError(null);
    aoidotsApi.getFastshSettings().then((value) => { if (active) setData(value); })
      .catch(() => { if (active) setError("fastsh 設定を取得できませんでした。"); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [online, revision]);
  const save = async (enabled: boolean) => {
    if (!online || busy || !data?.can_edit) return;
    setBusy(true); setError(null);
    try { setData(await aoidotsApi.patchFastshSettings(enabled)); }
    catch { setError("fastsh 設定を保存できませんでした。接続と権限を確認してください。"); }
    finally { setBusy(false); }
  };
  return <View style={styles.section} testID="aoidots-fastsh-settings">
    <Text style={styles.heading}>fastsh</Text>
    {!online ? <Text style={styles.text}>オフラインのため設定を取得・保存できません。</Text> : null}
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {!data && online ? <Button onPress={() => setRevision((v) => v + 1)} disabled={busy}>{busy ? "読み込み中…" : "再取得"}</Button> : null}
    {data ? <>
      <View style={styles.row}><Text style={styles.text}>fastsh を使用する</Text><Switch testID="aoidots-fastsh-toggle" accessibilityLabel="fastsh を使用する" value={data.configured_enabled} disabled={!online || busy || !data.can_edit} onValueChange={(value) => void save(value)} /></View>
      <Text style={styles.text}>実効設定: {data.enabled ? "有効" : "無効"}</Text>
      <Text style={styles.text}>状態: {data.available ? "利用可能" : "利用不可"}{data.version ? ` (${data.version})` : ""}</Text>
      {data.env_override !== null ? <Text style={styles.text}>環境変数が優先されています（{data.env_override ? "有効" : "無効"}）。保存した設定は環境変数を外すと適用されます。</Text> : null}
      {!data.can_edit ? <Text style={styles.text}>この設定は閲覧のみです。</Text> : null}
    </> : null}
  </View>;
}
const styles = StyleSheet.create({ section: { gap: 8 }, heading: { color: "#cdd6f4", fontSize: 18, fontWeight: "bold" }, text: { color: "#cdd6f4" }, error: { color: "#f38ba8" }, row: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 } });
