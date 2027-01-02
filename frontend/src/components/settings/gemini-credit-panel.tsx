"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { pyFetch } from "./llm-model-section-types";
import { describeSettingsSaveError } from "./settings-connection";
import { formatJaDateTime } from "@/lib/model-role-billing";
import type { components } from "@/lib/api-types.gen";

type Profile = "gemini-free" | "gemini-promo";
type Bucket = { grant_id: string; amount: string; currency: string; starts_at: string; expires_at: string; usd_per_unit_lower_bound: string; fx_observed_at: string; fx_source: string };
type Context = components["schemas"]["GeminiObservationResponse"];
type Quota = { reset_policy?: { [key: string]: unknown } };
const blankBucket = (): Bucket => ({ grant_id: "", amount: "", currency: "USD", starts_at: "", expires_at: "", usd_per_unit_lower_bound: "", fx_observed_at: "", fx_source: "cloud_billing_export" });
const iso = (value: string) => new Date(value).toISOString();
const reasonLabels: Record<string, string> = {
  gemini_observation_missing: "確認記録がありません", stale_evidence: "確認記録が古くなっています", stale_fx: "為替の確認が古くなっています",
  credential_changed: "キーが変更されています", missing_binding: "プロジェクトまたは請求先が未確認です", project_not_free: "無料プロジェクトを確認できません",
  gemini_credential_unverified: "資格情報を確認できません", gemini_promo_usage_price_unknown: "使用額が不明です", gemini_promo_usage_incomplete: "使用履歴が不完全です",
  gemini_promo_hold_unverified: "予約額を確認できません", gemini_promo_scope_unverified: "台帳の区分を確認できません", gemini_promo_scope_mismatch: "台帳の区分が一致しません",
  gemini_credential_disabled: "資格情報が無効です", budget_exhausted: "利用可能な予算がありません", gemini_promo_reservation_unverified: "使用履歴の予約を確認できません",
  gemini_credential_binding_mismatch: "キーが変更されています。管理者がキーとの対応を確認してください",
  credit_admin_confirmation_required: "対象行またはキーとの対応を確認できません。管理者がプロジェクト・請求先・全付与を照合し、確認記録を保存してください",
  gemini_observation_changed: "同期中に確認記録が更新されました。再読み込みしてからやり直してください",
  gemini_observation_out_of_order: "取得した観測日時が保存済みの記録より前です",
  google_login_required: "専用 Edge で Google にログインしてから、再度同期してください",
  browser_owner_mismatch: "専用 Edge の登録済み所有者が操作してください",
  browser_unavailable: "専用 Edge を利用できません",
  browser_busy: "専用 Edge が別の処理を実行中です。処理が終わってから再試行してください",
  login_browser_open_failed: "ログイン用の専用 Edge を開けませんでした",
  credit_sync_storage_unavailable: "確認記録を読み書きできません。しばらくしてから再試行してください",
  browser_read_failed: "専用 Edge から Google AI Studio を読み取れませんでした",
  billing_page_unexpected: "Google AI Studio の公式請求ページを確認できません",
  billing_scope_unverified: "請求先アカウント ID とプロジェクト ID の対応を確認できません",
  billing_scope_mismatch: "Google AI Studio の請求先またはプロジェクトが確認記録と一致しません",
  credit_panel_unverified: "Gemini API に適用されるクレジットのパネルを確認できません",
  credit_row_count_mismatch: "パネルの対象件数と読み取った付与の件数が一致しません",
  credit_row_invalid: "付与ごとの残額または付与条件を確認できません",
  credit_currency_unverified: "残額の通貨を確認できません",
  credit_expiry_unverified: "付与の有効期限を確認できません",
  credit_balance_mismatch: "パネルの表示残高と付与ごとの残額の合計が一致しません",
  invalid_fx_source: "為替の出典を確認できません。確認記録を更新してください",
  invalid_evidence: "残額・期限・為替・外部消費への引当を確認できません",
};

function evidenceError(error: unknown, fallback: string) {
  return (error instanceof Error && reasonLabels[error.message]) || describeSettingsSaveError(error, fallback);
}

function GrantEditor({ bucket, onChange, onRemove, canRemove }: { bucket: Bucket; onChange: (bucket: Bucket) => void; onRemove: () => void; canRemove: boolean }) {
  const field = (key: keyof Bucket, label: string, type: string) => <label key={key}>{label}<Input type={type} value={bucket[key]} onChange={(event) => onChange({ ...bucket, [key]: event.target.value })} /></label>;
  return <div className="grid gap-2 rounded border p-2 sm:grid-cols-2">
    {field("grant_id", "付与 ID", "text")}{field("amount", "残額", "number")}{field("currency", "通貨", "text")}{field("starts_at", "開始日時（任意）", "datetime-local")}{field("expires_at", "有効期限", "datetime-local")}
    {bucket.currency.trim().toUpperCase() !== "USD" && <>{field("usd_per_unit_lower_bound", "保守的な USD 換算下限", "number")}{field("fx_observed_at", "為替観測日時", "datetime-local")}<label>為替の出典<AppSelect value={bucket.fx_source} onChange={(event) => onChange({ ...bucket, fx_source: event.target.value })}><option value="cloud_billing_export">Cloud Billing export</option><option value="bank_quote">銀行の見積</option></AppSelect></label></>}
    <Button size="xs" variant="outline" disabled={!canRemove} onClick={onRemove}>この付与を削除</Button>
  </div>;
}

export function GeminiCreditPanel({ quota, onChanged }: { quota?: Quota; onChanged: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [profile, setProfile] = useState<Profile>("gemini-promo");
  const [context, setContext] = useState<Context | null>(null);
  const [project, setProject] = useState("");
  const [billing, setBilling] = useState("");
  const [observed, setObserved] = useState("");
  const [reserve, setReserve] = useState("");
  const [buckets, setBuckets] = useState<Bucket[]>([blankBucket()]);
  const [confirmed, setConfirmed] = useState(false);
  const [freeConfirmed, setFreeConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function load(selected: Profile) {
    setBusy(true); setMessage(""); setContext(null); setConfirmed(false); setFreeConfirmed(false);
    setProject(""); setBilling(""); setObserved(""); setReserve(""); setBuckets([blankBucket()]);
    try { setContext(await pyFetch<Context>(`/free-team/gemini/evidence/${selected}`)); }
    catch (error) { setMessage(describeSettingsSaveError(error, "Google の確認記録を取得できませんでした")); }
    finally { setBusy(false); }
  }
  async function submit() {
    setBusy(true); setMessage("");
    try {
      const body = { verified: true, complete: true, observed_at: iso(observed), project_id: project.trim(), ...(profile === "gemini-free" ? { free_tier_confirmed: true, billing_disabled: true } : {
        account_project_key_verified: true, billing_account_id: billing.trim(), external_reserve_usd: reserve, buckets: buckets.map((bucket) => ({ grant_id: bucket.grant_id.trim(), amount: bucket.amount, currency: bucket.currency.trim().toUpperCase(), ...(bucket.starts_at ? { starts_at: iso(bucket.starts_at) } : {}), expires_at: iso(bucket.expires_at), gemini_api_eligible: true, ...(bucket.currency.trim().toUpperCase() !== "USD" ? { usd_per_unit_lower_bound: bucket.usd_per_unit_lower_bound, fx_observed_at: iso(bucket.fx_observed_at), fx_source: bucket.fx_source } : {}) }))
      }) };
      setContext(await pyFetch<Context>(`/free-team/gemini/evidence/${profile}`, { method: "POST", body: JSON.stringify(body) }));
      setConfirmed(false); setFreeConfirmed(false); setMessage("確認記録を保存しました"); await onChanged();
    } catch (error) { setMessage(evidenceError(error, "確認記録を保存できませんでした")); }
    finally { setBusy(false); }
  }
  async function syncBrowser() {
    setBusy(true); setMessage("");
    try {
      setContext(await pyFetch<Context>("/free-team/gemini/browser/sync", { method: "POST" }));
      setMessage("Google AI Studio の残高を同期しました");
      await onChanged();
    } catch (error) {
      setMessage(evidenceError(error, "Google AI Studio との同期に失敗しました"));
    } finally { setBusy(false); }
  }
  async function openLogin() {
    setBusy(true); setMessage("");
    try {
      await pyFetch("/free-team/gemini/browser/login", { method: "POST" });
      setMessage("サーバー側の専用 Edge を開きました。そこで Google にログインしてから同期してください");
    } catch (error) {
      setMessage(evidenceError(error, "専用 Edge を開けませんでした"));
    } finally { setBusy(false); }
  }
  async function saveMode(mode: string) {
    if (!quota?.reset_policy) { setMessage("既存の予算設定を取得できませんでした"); return; }
    setBusy(true); setMessage("");
    try {
      await pyFetch("/free-team/quota-pools/gemini-promo-monthly-usd", { method: "PATCH", body: JSON.stringify({ reset_policy: { ...quota.reset_policy, promo_mode: mode } }) });
      await onChanged(); await load("gemini-promo"); setMessage("予算の判定方法を保存しました");
    } catch (error) { setMessage(describeSettingsSaveError(error, "判定方法を保存できませんでした")); }
    finally { setBusy(false); }
  }
  const validBucket = (b: Bucket) => b.grant_id.trim() && b.amount !== "" && Number(b.amount) >= 0 && b.currency.trim() && b.expires_at && (b.currency.trim().toUpperCase() === "USD" || (Number(b.usd_per_unit_lower_bound) > 0 && b.fx_observed_at && b.fx_source));
  const valid = confirmed && project.trim() && observed && (profile === "gemini-free" ? freeConfirmed : billing.trim() && reserve !== "" && Number(reserve) > 0 && buckets.length > 0 && buckets.every(validBucket));
  return <section className="space-y-2 rounded border p-2 text-xs" data-testid="gemini-credit-panel">
    <Button size="sm" variant="outline" aria-expanded={open} onClick={() => { setOpen(!open); if (!open) void load(profile); }}>Gemini の Google 確認記録</Button>
    {open && <div className="space-y-3">
      <p>Google Cloud Console の読み取り結果を管理者が記録します。Google に設定変更は行いません。<a className="underline" href="https://console.cloud.google.com/billing" target="_blank" rel="noreferrer">Google Cloud Console の請求</a></p>
      <p>共有先の使用や Google の集計遅延により、残高を確認しても費用ゼロは保証できません。有料への自動切替はありません。</p>
      <label className="block">確認対象<AppSelect aria-label="Gemini の確認対象" value={profile} disabled={busy} onChange={(event) => { const next = event.target.value as Profile; setProfile(next); void load(next); }}><option value="gemini-promo">プロモーションクレジット</option><option value="gemini-free">別の無料プロジェクト</option></AppSelect></label>
      {profile === "gemini-promo" && <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={busy || context?.sync_status !== "browser_available"} onClick={() => void syncBrowser()}>Google AI Studio と同期</Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void openLogin()}>専用 Edge でログイン</Button>
        <HelpPopover label="Google AI Studio 同期の条件">最初にキー・請求先・プロジェクト・全付与を照合し、確認記録を保存してください。同じ表示の付与が複数ある場合も、行ごとに別の付与 ID で記録してください。為替と外部消費への引当は管理者の記録を使用します。</HelpPopover>
      </div>}
      {context && <div role="status" className="space-y-1">
        <p>確認の状態・鮮度　{context.status === "observed" ? "確認済み" : "停止中"} {context.reason ? `（${reasonLabels[context.reason] ?? context.reason}）` : ""}{context.sync_status === "manual_required" && " / Console の管理者確認が必要です"}</p>
        {context.observation ? <><p>{context.observation.source === "google_ai_studio_browser" ? "Google AI Studio 同期" : "Google Console 管理者確認"} {formatJaDateTime(context.observation.observed_at)} / 記録 {formatJaDateTime(context.observation.recorded_at)} / Project {context.observation.project_id}{context.observation.billing_account_id ? ` / 請求先 ${context.observation.billing_account_id}` : ""}</p>
          {context.observation.buckets && <p>対象の付与 {context.observation.buckets.length} 件</p>}
          {context.observation.buckets?.map((b) => <p key={b.grant_id}>付与 {b.grant_id}　{b.amount} {b.currency} / {b.gemini_api_eligible ? "Gemini API 対象" : "対象外"} / 開始 {formatJaDateTime(b.starts_at ?? undefined) || "指定なし"} / 期限 {formatJaDateTime(b.expires_at)}{b.currency !== "USD" ? ` / 保守的換算 ${b.usd_per_unit_lower_bound} USD、${formatJaDateTime(b.fx_observed_at ?? undefined)}、${b.fx_source}` : ""}</p>)}
          <p>外部消費・安全余裕: {context.observation.external_reserve_usd ?? "—"} USD</p></> : <p>Google の観測は未記録です。</p>}
        {profile === "gemini-promo" && <p>観測残高からの利用可能額: {context.available_usd ?? "—"} USD / ローカル使用: {context.local_used_usd ?? "—"} USD / 予約: {context.local_reserved_usd ?? "—"} USD / 他経路: {context.local_cross_route_usd ?? "—"} USD</p>}
      </div>}
      {profile === "gemini-promo" && context && <div className="flex flex-wrap items-end gap-2"><label>予算の判定方法<AppSelect aria-label="Gemini 予算の判定方法" value={context.promo_mode ?? "monthly_cap"} disabled={busy} onChange={(event) => void saveMode(event.target.value)}><option value="monthly_cap">既存の月額上限</option><option value="credit_balance">確認済み残高に連動</option></AppSelect></label></div>}
      <div className="grid gap-2 sm:grid-cols-2"><label>Google Project ID<Input value={project} onChange={(e) => setProject(e.target.value)} /></label><label>Console での観測日時<Input type="datetime-local" value={observed} onChange={(e) => setObserved(e.target.value)} /></label>
      {profile === "gemini-promo" && <><label>請求先アカウント ID<Input placeholder="000000-000000-000000" value={billing} onChange={(e) => setBilling(e.target.value)} /></label><label>外部消費と安全の余裕（USD）<Input type="number" min="0" step="any" value={reserve} onChange={(e) => setReserve(e.target.value)} /></label></>}</div>
      {profile === "gemini-promo" && <div className="space-y-2"><p>Gemini API に使える、期限のある全付与を個別に入力</p>{buckets.map((bucket, i) => <GrantEditor key={i} bucket={bucket} canRemove={buckets.length > 1} onChange={(value) => setBuckets((old) => old.map((item, n) => n === i ? value : item))} onRemove={() => setBuckets((old) => old.filter((_, n) => n !== i))} />)}<Button size="xs" variant="outline" onClick={() => setBuckets((old) => [...old, blankBucket()])}>付与を追加</Button></div>}
      {profile === "gemini-free" && <label className="flex gap-2"><Checkbox checked={freeConfirmed} onCheckedChange={setFreeConfirmed} />この別プロジェクトは無料枠の対象で、請求が無効です（キー名の Free だけでは確認できません）</label>}
      <label className="flex gap-2"><Checkbox checked={confirmed} onCheckedChange={setConfirmed} />現在のキーが上記 Project に属し、Console の対象範囲{profile === "gemini-promo" ? "・請求先との対応と全付与" : ""}を確認しました</label>
      <Button size="sm" disabled={busy || !valid} onClick={() => void submit()}>観測を記録</Button>
      {busy && <p role="status">処理中...</p>}{message && <p role="status">{message}</p>}
    </div>}
  </section>;
}
