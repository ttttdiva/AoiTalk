"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Gauge, Info, Loader2, RefreshCw } from "lucide-react";
import type { components } from "@/lib/api-types.gen";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { pyFetch } from "./llm-model-section-types";
import { SettingsDisclosure } from "./settings-disclosure";
import { SettingsInlineNotice } from "./settings-connection";
import { MuseSignIn } from "./agent-map/muse-sign-in";

type Snapshot = components["schemas"]["ProviderUsageLimitsResponse"];
type Provider = components["schemas"]["ProviderUsage"];
type Window = components["schemas"]["UsageWindow"];

const statuses: Record<string, string> = {
  ok: "取得済み", stale: "古い観測値", unavailable: "取得不可", not_configured: "未設定",
  auth_required: "再ログインが必要", error: "取得失敗",
};
const units: Record<string, string> = { tokens: "トークン", requests: "リクエスト", usd: "USD", percent: "%" };
const formatValue = (value: number | null | undefined, unit: string) => value == null ? "不明" : `${new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 4 }).format(value)} ${units[unit] ?? unit}`;
const formatDate = (value: string | null | undefined) => {
  if (!value) return "不明";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "不明" : date.toLocaleString("ja-JP");
};
function resetRemaining(value: string | null | undefined, now: number) {
  if (!value) return "リセット時刻不明";
  const ms = Date.parse(value) - now;
  if (!Number.isFinite(ms)) return "リセット時刻不明";
  if (ms <= 0) return "リセット済み（再取得待ち）";
  const minutes = Math.ceil(ms / 60000);
  const hours = Math.floor(minutes / 60);
  return `リセットまで あと${hours}時間${minutes % 60}分`;
}

function UsageMeter({ provider, window: item, now }: { provider: Provider; window: Window; now: number }) {
  const percent = item.used_percent == null || !Number.isFinite(item.used_percent) ? null : Math.max(0, Math.min(100, item.used_percent));
  const color = percent == null ? "" : percent >= 90 ? "bg-red-500" : percent >= 70 ? "bg-amber-500" : "bg-primary";
  return (
    <Popover>
      <PopoverTrigger
        openOnHover
        delay={0}
        nativeButton={false}
        render={<div role="button" tabIndex={0} />}
        aria-label={`${item.label}の詳細`}
        className="block w-full cursor-default space-y-1 rounded p-1 text-left hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs">
        <div className="flex items-center gap-1 font-medium">
          {item.label}
          <Info aria-hidden className="size-3.5 text-muted-foreground" />
        </div>
        <span>{percent == null ? "取得不可" : `${Number(percent.toFixed(1))}%`} · {provider.id === "jev" ? "確認時点" : resetRemaining(item.resets_at, now)}</span>
      </div>
      {percent == null ? (
        <div aria-label={`${item.label}: 使用率不明`} className="h-2 rounded-full border bg-[repeating-linear-gradient(135deg,transparent,transparent_3px,var(--muted-foreground)_3px,var(--muted-foreground)_4px)] opacity-40" />
      ) : (
        <div role="meter" aria-label={item.label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} className="h-2 overflow-hidden rounded-full bg-muted-foreground/20">
          <div className={`h-full rounded-full ${color}`} style={{ width: `${percent}%` }} />
        </div>
      )}
      </PopoverTrigger>
            <PopoverContent side="top" className="w-72 space-y-1 text-xs">
              <div>使用済み: {formatValue(item.used, item.unit)}</div>
              <div>上限: {formatValue(item.limit, item.unit)}</div>
              <div>残量: {formatValue(item.remaining, item.unit)}</div>
              <div>リセット: {formatDate(item.resets_at)}</div>
              <div>期間: {item.window_duration_seconds == null ? "不明" : `${Math.round(item.window_duration_seconds / 60)}分`}</div>
              <div>取得元: {provider.source || "不明"}</div>
              <div>観測時刻: {formatDate(provider.observed_at)}</div>
              {item.note && <div>{item.note}</div>}
            </PopoverContent>
    </Popover>
  );
}

type JevCredit = components["schemas"]["JevCreditObservation"];
const creditFields = [
  ["grant_usd", "月次付与額 (USD)", "number"],
  ["remaining_usd", "月次残額 (USD)", "number"],
  ["expires_on", "有効期限", "date"],
  ["cumulative_spend_usd", "累計利用額 (USD・任意)", "number"],
  ["cumulative_tokens", "累計トークン (任意)", "number"],
  ["cumulative_paid_usd", "累計自己負担額 (USD・任意)", "number"],
] as const;
function JevCreditEditor({ onSaved }: { onSaved: (snapshot: Snapshot) => void }) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setSaving(true);
    setNotice("");
    const body: JevCredit = {
      grant_usd: values.grant_usd,
      remaining_usd: values.remaining_usd,
      expires_on: values.expires_on,
      cumulative_spend_usd: values.cumulative_spend_usd || null,
      cumulative_tokens: values.cumulative_tokens ? Number(values.cumulative_tokens) : null,
      cumulative_paid_usd: values.cumulative_paid_usd || null,
    };
    try {
      onSaved(await pyFetch<Snapshot>("/provider-usage/jev/credit", {
        method: "PUT", body: JSON.stringify(body),
      }));
      setNotice("公式確認値を保存しました。");
      setValues({});
    } catch {
      setNotice("保存できませんでした。金額・日付・管理者権限を確認してください。");
    } finally {
      setSaving(false);
    }
  };
  return <details className="text-xs">
    <summary className="cursor-pointer font-medium">公式残高を記録</summary>
    <form className="mt-2 space-y-2" onSubmit={submit}>
      <p className="text-muted-foreground">TypeSafe BillingのMonthly creditの金額・残額・期限を入力。自動更新値ではありません。</p>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {creditFields.map(([key, label, type], index) => <div key={key} className="space-y-1">
          <Label htmlFor={"jev-credit-" + key} className="text-xs">{label}</Label>
          <Input id={"jev-credit-" + key} type={type} value={values[key] ?? ""}
            required={index < 3} min={type === "number" ? (key === "grant_usd" ? 0.0001 : 0) : undefined}
            step={type === "number" ? (key === "cumulative_tokens" ? 1 : "0.0001") : undefined}
            onChange={(event) => setValues((previous) => ({ ...previous, [key]: event.target.value }))}
            disabled={saving} />
        </div>)}
      </div>
      <Button size="sm" variant="outline" type="submit" disabled={saving}>{saving ? "保存中…" : "保存"}</Button>
      {notice && <p role="status">{notice}</p>}
    </form>
  </details>;
}

export function ProviderUsageGaugesSection({ isAdmin = false }: { isAdmin?: boolean } = {}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [openingLogin, setOpeningLogin] = useState(false);
  const [loginNotice, setLoginNotice] = useState<{ provider: string; message: string } | null>(null);
  const openLogin = async (provider: string, surface: string) => {
    setOpeningLogin(true);
    try {
      await pyFetch(`/provider-usage/${surface}/browser/login`, { method: "POST" });
      setLoginNotice({ provider, message: "AoiTalk のブラウザを開きました。担当のアカウントでログインしてから「再取得」を押してください。" });
    } catch {
      setLoginNotice({ provider, message: "ログイン画面を開けませんでした。AoiTalk の持ち主のアカウントと専用ブラウザの接続を確認してください。" });
    } finally {
      setOpeningLogin(false);
    }
  };
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const sequence = useRef(0);
  const refreshingRef = useRef(false);
  const load = useCallback(async (refresh = false) => {
    if (refreshingRef.current) return;
    const current = ++sequence.current;
    if (refresh) { refreshingRef.current = true; setRefreshing(true); }
    try {
      const result = await pyFetch<Snapshot>(`/provider-usage/limits${refresh ? "/refresh" : ""}`, refresh ? { method: "POST" } : undefined);
      if (current === sequence.current) { setSnapshot(result); setError(""); }
    } catch {
      if (current === sequence.current) setError("AI利用枠の取得に失敗しました");
    } finally {
      if (refresh) { refreshingRef.current = false; setRefreshing(false); }
    }
  }, []);
  // 閉じた行の summary 用に 1 回だけ取得する。
  useEffect(() => {
    const currentSequence = sequence;
    void Promise.resolve().then(() => load());
    return () => { currentSequence.current++; };
  }, [load]);
  // 60 秒ごとの再取得は開いている間だけ行う。
  useEffect(() => {
    if (!open) return;
    const timer = window.setInterval(() => { setNow(Date.now()); void load(); }, 60_000);
    return () => window.clearInterval(timer);
  }, [open, load]);

  const providers = snapshot?.providers ?? [];
  const okCount = providers.filter((provider) => provider.status === "ok").length;
  const nearLimit = providers.filter((provider) => (provider.windows ?? []).some((item) => item.used_percent != null && item.used_percent >= 80)).length;
  const summary = snapshot && providers.length > 0 ? (
    <>
      <Badge variant="secondary">取得済み {okCount}/{providers.length}</Badge>
      {nearLimit > 0 && <Badge variant="destructive">上限に近い {nearLimit}</Badge>}
    </>
  ) : undefined;

  return (
    <SettingsDisclosure
      title="AI利用枠"
      icon={<Gauge className="size-4" />}
      summary={summary}
      id="provider-usage-limits"
      targetId="provider-usage-limits"
      open={open}
      onOpenChange={setOpen}
      help="各 AI プロバイダの利用枠と、リセットまでの残り時間です。"
    >
      <div className="flex justify-end">
        <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void load(true)}>
          {refreshing ? <Loader2 className="size-4 animate-spin" /> : <RefreshCw className="size-4" />}再取得
        </Button>
      </div>
      {error && <SettingsInlineNotice tone="error" action={{ label: "再読み込み", onClick: () => void load() }}>{error}</SettingsInlineNotice>}
      {!snapshot && !error && <p className="text-sm text-muted-foreground">取得中…</p>}
      <div className="space-y-3">
        {providers.map((provider) => (
          <section key={provider.id} aria-label={provider.label} className="space-y-2 rounded-md border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-medium">{provider.label}</h3><Badge variant="outline">{provider.id === "gpt_dots" && provider.status === "ok" ? "固定上限なし" : (statuses[provider.status] ?? provider.status)}</Badge></div>
            {provider.detail_message && <p className="text-xs text-muted-foreground">{provider.detail_message}</p>}
            {provider.status === "auth_required" && provider.id === "muse" && <MuseSignIn onFinished={() => void load(true)} />}
            {provider.status === "auth_required" && provider.id === "grok_bot" && (
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" disabled={openingLogin} onClick={() => void openLogin(provider.id, provider.id)}>
                  Grok にログイン
                </Button>
                <Button size="sm" variant="outline" disabled={openingLogin}
                  onClick={() => void openLogin(provider.id, "grok_bot_legacy")}>旧 Cursor プランでログイン</Button>
              </div>
            )}
            {provider.status === "auth_required" && loginNotice?.provider === provider.id && <p role="status" className="text-xs">{loginNotice.message}</p>}
            {provider.observed_at && (provider.windows ?? []).length === 0 && <p className="text-xs text-muted-foreground">{provider.id === "grok_bot" && provider.detail_message?.includes("を検知") ? "検知時刻" : "観測時刻"}: {formatDate(provider.observed_at)}</p>}
            {(provider.windows ?? []).length === 0 && !(provider.id === "gpt_dots" && provider.status === "ok") && <p className="text-xs text-muted-foreground">利用率を取得できません</p>}
            {(provider.windows ?? []).map((item) => <UsageMeter key={item.key} provider={provider} window={item} now={now} />)}
            {provider.id === "jev" && isAdmin && <JevCreditEditor onSaved={(result) => {
              sequence.current++; setSnapshot(result); setError("");
            }} />}
          </section>
        ))}
      </div>
    </SettingsDisclosure>
  );
}
