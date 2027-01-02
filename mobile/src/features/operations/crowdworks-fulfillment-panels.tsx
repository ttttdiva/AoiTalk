import React from "react";
import { StyleSheet, View } from "react-native";
import { Button, Switch, Text, TextInput } from "react-native-paper";
import type { FulfillmentBlocking, FulfillmentConditions, FulfillmentStatus } from "../../lib/crowdworks-fulfillment-api";
import {
  AI_USAGE_LABELS,
  DEADLINE_SOURCE_LABELS,
  MAX_DEADLINE_CHARS,
  MAX_MATERIAL_CHARS,
  MAX_NOTE_CHARS,
  MAX_RECEIVED_MATERIALS,
  deadlineSummary,
  jobStatusLabel,
  parseReceivedMaterials,
  type FulfillmentForm,
} from "./crowdworks-fulfillment";

/** 案件・受注 Job の状態。 */
export function SummaryPanel({ status }: { status: FulfillmentStatus }) {
  return <View style={styles.card} testID="cw-summary">
    <Text variant="titleMedium" style={styles.text}>{status.title || "（無題の案件）"}</Text>
    <Text style={styles.muted}>案件の状態: {status.status ?? "不明"}{status.workflow_stage ? ` · 段階 ${status.workflow_stage}` : ""}{status.worker_kind ? ` · 種別 ${status.worker_kind}` : ""}</Text>
    <Text style={styles.text} testID="cw-job-status">受注 Job: {jobStatusLabel(status.fulfillment_job_status)}</Text>
    {status.fulfillment_blocked_reason ? <Text style={styles.muted}>保留理由: {status.fulfillment_blocked_reason}</Text> : null}
    {status.awaiting_human ? <View style={styles.info} testID="cw-awaiting-human">
      <Text style={styles.text}>受注 Job が人の回答を待っています: {status.awaiting_human.question}</Text>
      <Text style={styles.muted}>前提が揃った状態で下の「確認を記録して続行」を押すと、続行の回答が送られます。</Text>
    </View> : null}
  </View>;
}

/** いま開始前確認が止めている理由。空なら前提は揃っている。 */
export function BlockingPanel({ blocking, evaluated }: { blocking: FulfillmentBlocking[]; evaluated: boolean }) {
  if (!evaluated) {
    return <View style={styles.card} testID="cw-blocking">
      <Text variant="titleSmall" style={styles.text}>開始前確認が止めている理由</Text>
      <Text style={styles.muted}>この案件は受注済みの状態ではないため、いまの前提を評価できません。</Text>
    </View>;
  }
  return <View style={styles.card} testID="cw-blocking">
    <Text variant="titleSmall" style={styles.text}>開始前確認が止めている理由</Text>
    {blocking.length ? blocking.map(item => <Text key={`${item.code}:${item.message}`} style={styles.alertText} testID="cw-blocking-item">・{item.message}</Text>)
      : <Text style={styles.okText}>前提は揃っています</Text>}
  </View>;
}

function Line({ label, children, testID }: { label: string; children: React.ReactNode; testID?: string }) {
  return <View style={styles.line} testID={testID}>
    <Text style={styles.label}>{label}</Text>
    {children}
  </View>;
}

/** 制作の条件。納期・AI 利用条件・顧客提供素材・本人情報。 */
export function ConditionsPanel({ conditions }: { conditions: FulfillmentConditions }) {
  const deadline = deadlineSummary(conditions.deadline);
  const source = conditions.deadline.source ? (DEADLINE_SOURCE_LABELS[conditions.deadline.source] ?? conditions.deadline.source) : null;
  const materials = conditions.materials;
  const personal = conditions.personal_info;
  return <View style={styles.card} testID="cw-conditions">
    <Text variant="titleSmall" style={styles.text}>制作の条件</Text>
    <Line label="契約上の納期" testID="cw-condition-deadline">
      <View style={deadline.tone === "alert" ? styles.warning : undefined} testID={deadline.tone === "alert" ? "cw-deadline-warning" : "cw-deadline-ok"} accessibilityRole={deadline.tone === "alert" ? "alert" : undefined}>
        <Text style={deadline.tone === "alert" ? styles.alertText : styles.text}>{deadline.headline}</Text>
        {deadline.detail ? <Text style={styles.text}>{deadline.detail}</Text> : null}
      </View>
      {source && conditions.deadline.delivery_deadline_at ? <Text style={styles.muted}>出典: {source}</Text> : null}
      {conditions.deadline.evidence ? <Text style={styles.muted}>根拠: {conditions.deadline.evidence}</Text> : null}
      {conditions.deadline.delivery_estimate ? <Text style={styles.muted}>応募時に提示した納期: {conditions.deadline.delivery_estimate}</Text> : null}
    </Line>
    <Line label="AI 利用条件" testID="cw-condition-ai">
      <Text style={conditions.ai_usage.status === "forbidden" ? styles.alertText : styles.text}>{AI_USAGE_LABELS[conditions.ai_usage.status] ?? conditions.ai_usage.status}</Text>
      {conditions.ai_usage.evidence ? <Text style={styles.muted}>根拠: {conditions.ai_usage.evidence}</Text> : null}
    </Line>
    <Line label="顧客提供素材" testID="cw-condition-materials">
      <Text style={styles.text}>必要な素材: {materials.required?.length ? materials.required.join("、") : "記載なし"}</Text>
      <Text style={styles.text}>人が登録した受領済み素材: {materials.received?.length ? materials.received.join("、") : "なし"}</Text>
      <Text style={materials.confirmed || !materials.required?.length ? styles.text : styles.alertText}>受領確認: {materials.confirmed ? "確認済み" : "未確認"}</Text>
      {materials.note ? <Text style={styles.muted}>メモ: {materials.note}</Text> : null}
    </Line>
    <Line label="本人情報" testID="cw-condition-personal">
      <Text style={styles.text}>必要な項目: {personal.required ? (personal.items?.length ? personal.items.join("、") : "あり（項目の記載なし）") : "不要"}</Text>
      <Text style={personal.required && !personal.profile_present ? styles.alertText : styles.text}>応募者プロフィール: {personal.profile_present ? "登録あり" : "未入力"}</Text>
    </Line>
  </View>;
}

type FormProps = {
  form: FulfillmentForm;
  onChange: (patch: Partial<FulfillmentForm>) => void;
  onSubmit: () => void;
  busy: boolean;
  /** 受注済み以外の案件など、記録できない状態。 */
  disabledReason?: string | null;
  notice: string;
  error: string;
};

/** 人にしか確認できない前提の記録フォーム。失敗しても入力は保持する。 */
export function ConfirmationForm({ form, onChange, onSubmit, busy, disabledReason, notice, error }: FormProps) {
  const materialCount = parseReceivedMaterials(form.receivedMaterials).length;
  const locked = busy || Boolean(disabledReason);
  return <View style={styles.card} testID="cw-form">
    <Text variant="titleSmall" style={styles.text}>人による確認の記録</Text>
    <Text style={styles.muted}>AI は作らない、人にしか確認できない前提を記録します。</Text>
    {disabledReason ? <Text style={styles.muted} testID="cw-form-disabled">{disabledReason}</Text> : null}
    <View style={styles.switchRow}>
      <Text style={[styles.text, styles.switchLabel]}>顧客素材を受領した</Text>
      <Switch testID="cw-materials-confirmed" accessibilityLabel="顧客素材を受領した" value={form.materialsConfirmed} onValueChange={materialsConfirmed => onChange({ materialsConfirmed })} disabled={locked} />
    </View>
    <View style={styles.switchRow}>
      <Text style={[styles.text, styles.switchLabel]}>本人確認書類など本人情報を用意した</Text>
      <Switch testID="cw-identity-confirmed" accessibilityLabel="本人確認書類など本人情報を用意した" value={form.identityConfirmed} onValueChange={identityConfirmed => onChange({ identityConfirmed })} disabled={locked} />
    </View>
    <TextInput
      testID="cw-received-materials"
      accessibilityLabel="受領済み素材（1行に1件）"
      label={`受領済み素材（1行に1件・最大${MAX_RECEIVED_MATERIALS}件・各${MAX_MATERIAL_CHARS}文字）`}
      value={form.receivedMaterials}
      onChangeText={receivedMaterials => onChange({ receivedMaterials })}
      multiline
      disabled={locked}
    />
    <Text style={materialCount > MAX_RECEIVED_MATERIALS ? styles.alertText : styles.muted}>{materialCount} / {MAX_RECEIVED_MATERIALS} 件</Text>
    <TextInput
      testID="cw-deadline-at"
      accessibilityLabel="契約上の納期（YYYY-MM-DD）"
      label="契約上の納期（YYYY-MM-DD）"
      placeholder="2026-12-01"
      value={form.deadlineAt}
      onChangeText={deadlineAt => onChange({ deadlineAt })}
      maxLength={MAX_DEADLINE_CHARS}
      autoCapitalize="none"
      autoCorrect={false}
      disabled={locked}
    />
    <View style={styles.switchRow}>
      <Text style={[styles.text, styles.switchLabel]}>納期の定めが無い（相談）ことを確認した</Text>
      <Switch testID="cw-deadline-confirmed" accessibilityLabel="納期の定めが無い（相談）ことを確認した" value={form.deadlineConfirmed} onValueChange={deadlineConfirmed => onChange({ deadlineConfirmed })} disabled={locked} />
    </View>
    <TextInput
      testID="cw-note"
      accessibilityLabel="メモ"
      label={`メモ（${MAX_NOTE_CHARS}文字まで）`}
      value={form.note}
      onChangeText={note => onChange({ note })}
      maxLength={MAX_NOTE_CHARS}
      multiline
      disabled={locked}
    />
    {notice ? <Text accessibilityRole="alert" style={styles.okText} testID="cw-notice">{notice}</Text> : null}
    {error ? <Text accessibilityRole="alert" style={styles.alertText} testID="cw-error">{error}</Text> : null}
    <Button testID="cw-submit" accessibilityLabel="確認を記録して続行" mode="contained" loading={busy} disabled={locked} onPress={onSubmit}>確認を記録して続行</Button>
  </View>;
}

const styles = StyleSheet.create({
  card: { backgroundColor: "#313244", padding: 12, borderRadius: 8, gap: 6 },
  info: { borderWidth: 1, borderColor: "#89b4fa", borderRadius: 8, padding: 8, gap: 4 },
  warning: { borderWidth: 2, borderColor: "#f9e2af", backgroundColor: "#45403a", borderRadius: 8, padding: 8, gap: 4 },
  line: { gap: 2, paddingVertical: 4 },
  label: { color: "#89b4fa", fontWeight: "600" },
  switchRow: { flexDirection: "row", alignItems: "center", justifyContent: "space-between", gap: 8 },
  switchLabel: { flex: 1 },
  text: { color: "#cdd6f4" },
  muted: { color: "#a6adc8" },
  okText: { color: "#a6e3a1" },
  alertText: { color: "#f38ba8" },
});
