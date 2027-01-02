"use client";

import { describeSettingsReadError, describeSettingsSaveError } from "./settings-connection";
import { AppSelect } from "@/components/ui/app-select";

import { useCallback, useEffect, useId, useMemo, useState, type ReactNode } from "react";
import { Loader2, RefreshCcw, Save, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { pyFetch } from "./llm-model-section-types";
import { SettingsSwitch, SettingsToggleField } from "./settings-disclosure";
import { HelpPopover } from "@/components/ui/help-popover";
import { OpenAIConfirmationPanel } from "./openai-confirmation-panel";
import { OpenRouterQuotaObservation } from "./openrouter-quota-observation";
import { GeminiCreditPanel } from "./gemini-credit-panel";
import { HiapiCampaignSettings } from "./hiapi-campaign-settings";
import {
  BILLING_MODE_LABELS,
  FREE_TEAM_POOL_LABELS,
  QUOTA_METRIC_LABELS,
  USAGE_TIER_LABELS,
  formatJaDateTime,
  freeTeamStatusLabel,
  compactNumber,
  formatQuotaAmount,
  quotaPoolAmount,
  quotaPoolNames,
  sortQuotaPools,
  stopReasonLabel,
} from "@/lib/model-role-billing";
import { MODEL_ID_ONLY_TITLE, providerLabel } from "@/lib/provider-labels";

type Credential = {
  id: string;
  display_name: string;
  provider: string;
  billing_mode: string;
  enabled: boolean;
  configured: boolean;
  status: string;
};

type Candidate = {
  id: string;
  provider: string;
  model: string;
  effort?: string;
  priority: number;
  enabled: boolean;
  status: string;
  max_output_tokens: number;
  cooldown_until?: string | null;
  credential_profile_id?: string;
  quota_pool_ids?: string[];
};

const HIAPI_LEDGER_ID = "hiapi-campaign-ledger";
function isHiapiLedger(item: { id: string; provider: string; credential_profile_id?: string }) {
  return item.id === HIAPI_LEDGER_ID || item.provider === "hiapi-ledger" || item.credential_profile_id === HIAPI_LEDGER_ID;
}

type QuotaPool = {
  id: string;
  metric_type: string;
  limit: number;
  consumed: number;
  reserved: number;
  available: number | null;
  availability_state?: "provider_managed" | "local";
  daily_cap?: number;
  configured_daily_cap?: number;
  effective_daily_cap?: number;
  cap_restriction_reason?: string;
  usage_tier?: string;
  provider_external_delta?: number;
  model_group?: string | null;
  stop_reason?: string;
  reset_policy?: { kind?: string; timezone?: string; day?: number; hour?: number; billing_scope_id?: string; [key: string]: unknown };
  safety_margin_ratio: number;
  safety_margin_units: number;
  window_end?: string | null;
  last_provider_sync_at?: string | null;
  status: string;
};

type QuotaDraft = Partial<QuotaPool> & { billing_scope_id?: string };


type FreeTeamProfile = {
  display_name: string;
  enabled: boolean;
  main_pool_id: string;
  max_fallbacks: number;
  openrouter_free_tier?: 50 | 1000;
  pools: Record<string, { candidate_ids?: string[] }>;
};

type OpenAIUsageActualGroup = {
  actual_usage: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  input_cached_tokens: number | null;
  requests: number | null;
  limit: number;
  ratio: number | null;
  source: "ledger" | "openai_usage_api";
  actual_usage_state: string;
  last_synced_at: string | null;
  external_usage_estimate: number | null;
};

type FreeTeamResponse = {
  profile: FreeTeamProfile;
  credentials: Credential[];
  candidates: Candidate[];
  quota_pools: QuotaPool[];
  verification?: { status: string; stop_reason: string; external_usage_visibility: string };
  openai_usage_actual?: { groups?: Partial<Record<"sol" | "luna", OpenAIUsageActualGroup>> };
};

/** One compact row (name / 状態 / …) whose details (ids, caps, inputs) open on request. */
function Row({ summary, children, defaultOpen = false, testId }: { summary: ReactNode; children: ReactNode; defaultOpen?: boolean; testId?: string }) {
  const [open, setOpen] = useState(defaultOpen);
  return <div className="rounded border" data-testid={testId}>
    <div className="flex min-w-0 items-center gap-2 p-2">
      {summary}
      <Button type="button" size="xs" variant="ghost" className="ml-auto shrink-0" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "閉じる" : "詳細"}</Button>
    </div>
    <div className={open ? "border-t p-2" : "hidden"}>{children}</div>
  </div>;
}

/** Data ids (pool, credential, candidate) are shown small and muted next to their name. */
function MutedId({ children }: { children: ReactNode }) {
  return <span className="text-xs font-normal text-muted-foreground">{children}</span>;
}

function dailyCap(quota: QuotaPool): number {
  // Older usage responses put the Tier-clamped value in daily_cap. Editing
  // must use the persisted setting (or its limit/margins), never that guard.
  return quota.configured_daily_cap ?? Math.max(0, quota.limit - Math.max(quota.safety_margin_units, quota.limit * quota.safety_margin_ratio));
}


export function FreeTeamSettingsPanel({ quotaOnly = false }: { quotaOnly?: boolean } = {}) {
  const panelId = useId();
  const [data, setData] = useState<FreeTeamResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [savingProfile, setSavingProfile] = useState(false);
  const [openRouterTierDraft, setOpenRouterTierDraft] = useState<50 | 1000 | null>(null);
  const [savingOpenRouterTier, setSavingOpenRouterTier] = useState(false);
  const [refreshingOpenRouter, setRefreshingOpenRouter] = useState(false);
  const [apiKeys, setApiKeys] = useState<Record<string, string>>({});
  const [candidateDrafts, setCandidateDrafts] = useState<Record<string, Partial<Candidate>>>({});
  const [quotaDrafts, setQuotaDrafts] = useState<Record<string, QuotaDraft>>({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [settings, usage] = await Promise.all([
        pyFetch<Omit<FreeTeamResponse, "quota_pools">>("/free-team/settings"),
        pyFetch<Pick<FreeTeamResponse, "quota_pools" | "verification" | "openai_usage_actual">>("/free-team/usage"),
      ]);
      setData({
        ...settings,
        credentials: settings.credentials.filter((item) => !isHiapiLedger(item)),
        candidates: settings.candidates.filter((item) => !isHiapiLedger(item)),
        quota_pools: usage.quota_pools,
        verification: usage.verification ?? settings.verification,
        openai_usage_actual: usage.openai_usage_actual,
      });
      setLoadError(null);
    } catch (error) {
      setLoadError(describeSettingsReadError(error, "Free Team設定"));
    } finally {
      setLoading(false);
    }
  }, []);

  const reloadUsage = async () => {
    try {
      const usage = await pyFetch<Pick<FreeTeamResponse, "quota_pools" | "verification" | "openai_usage_actual">>("/free-team/usage");
      setData((current) => current ? { ...current, ...usage } : current);
    } catch (error) {
      toast.error(describeSettingsReadError(error, "Free Teamの使用量"));
    }
  };

  useEffect(() => {
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (!cancelled) void load();
    });
    return () => { cancelled = true; };
  }, [load]);

  const poolIds = useMemo(() => Object.keys(data?.profile.pools ?? {}), [data]);
  // Provider and model display names come from the model catalog; without it, ids are shown small and muted.
  const [catalog, setCatalog] = useState<Map<string, { label: string; models: Map<string, string> }>>(new Map());
  useEffect(() => {
    let active = true;
    pyFetch<unknown>("/llm/models").then((response) => {
      if (!active) return;
      const providers = (response as { providers?: Array<{ id: string; label?: string; models?: Array<{ id: string; label?: string }> }> } | null)?.providers ?? [];
      setCatalog(new Map(providers.map((provider) => [provider.id, { label: provider.label?.trim() || "", models: new Map((provider.models ?? []).map((model) => [model.id, model.label?.trim() || ""])) }])));
    }, () => undefined);
    return () => { active = false; };
  }, []);
  const labelOf = useCallback((provider: string, model: string) => {
    const entry = catalog.get(provider);
    return { provider: entry?.label || providerLabel(provider), model: entry?.models.get(model) || null };
  }, [catalog]);
  const poolNames = useMemo(() => quotaPoolNames(data?.quota_pools ?? [], data?.credentials ?? [], data?.candidates ?? [], labelOf), [data, labelOf]);
  const poolName = (id: string) => poolNames.get(id) ?? FREE_TEAM_POOL_LABELS[id] ?? null;
  const candidateName = (candidate: Candidate) => {
    const label = labelOf(candidate.provider, candidate.model);
    return `${label.provider ?? candidate.provider} · ${label.model ?? candidate.model}`;
  };

  const saveCredential = async (credential: Credential) => {
    const apiKey = apiKeys[credential.id]?.trim();
    try {
      await pyFetch(`/free-team/credentials/${encodeURIComponent(credential.id)}`, {
        method: "PUT",
        body: JSON.stringify({
          enabled: credential.enabled,
          ...(apiKey ? { api_key: apiKey } : {}),
        }),
      });
      setApiKeys((current) => ({ ...current, [credential.id]: "" }));
      toast.success(`${credential.display_name} を保存しました`);
      await load();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "認証設定を保存できませんでした"));
    }
  };

  const saveCandidate = async (candidate: Candidate) => {
    const draft = candidateDrafts[candidate.id] ?? {};
    try {
      await pyFetch(`/free-team/candidates/${encodeURIComponent(candidate.id)}`, {
        method: "PATCH",
        body: JSON.stringify({
          enabled: draft.enabled ?? candidate.enabled,
          model: draft.model ?? candidate.model,
          priority: draft.priority ?? candidate.priority,
          effort: draft.effort ?? candidate.effort ?? "",
          max_output_tokens: draft.max_output_tokens ?? candidate.max_output_tokens,
        }),
      });
      toast.success(`${candidateName(candidate)} を保存しました`);
      setCandidateDrafts((current) => { const next = { ...current }; delete next[candidate.id]; return next; });
      await load();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "候補設定を保存できませんでした"));
    }
  };

  const saveQuota = async (quota: QuotaPool) => {
    const draft = quotaDrafts[quota.id] ?? {};
    const trimmedScope = quota.id === "gemini-promo-monthly-usd" ? draft.billing_scope_id?.trim() : undefined;
    const currentScope = quota.reset_policy?.billing_scope_id ?? "";
    // Omit unchanged or empty scope so the existing ID or backend default is retained.
    const scope = trimmedScope && trimmedScope !== currentScope ? trimmedScope : undefined;
    if (scope !== undefined) {
      if (scope.length > 100 || ["default", "unknown", "none"].includes(scope.toLowerCase())) {
        toast.error("ローカル台帳の区分 ID は1〜100文字で、default / unknown / none 以外を指定してください");
        return;
      }
      if (!quota.reset_policy || typeof quota.reset_policy !== "object" || Array.isArray(quota.reset_policy)) {
        toast.error("既存のリセット設定を取得できませんでした");
        return;
      }
    }
    try {
      await pyFetch(`/free-team/quota-pools/${encodeURIComponent(quota.id)}`, {
        method: "PATCH",
        body: JSON.stringify({
          ...(quota.availability_state !== "provider_managed" || draft.limit !== undefined ? { limit: draft.limit ?? quota.limit } : {}),
          safety_margin_ratio: draft.safety_margin_ratio ?? quota.safety_margin_ratio,
          safety_margin_units: draft.safety_margin_units ?? quota.safety_margin_units,
          ...(draft.daily_cap !== undefined ? { daily_cap: draft.daily_cap } : {}),
          ...(scope !== undefined ? { reset_policy: { ...quota.reset_policy, billing_scope_id: scope } } : {}),
        }),
      });
      toast.success(`${poolName(quota.id) ?? quota.id} を保存しました`);
      setQuotaDrafts((current) => { const next = { ...current }; delete next[quota.id]; return next; });
      await load();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "クォータ設定を保存できませんでした"));
    }
  };

  const saveProfile = async () => {
    if (!data) return;
    setSavingProfile(true);
    try {
      const response = await pyFetch<{ profile: FreeTeamProfile }>("/free-team/settings", {
        method: "PUT",
        body: JSON.stringify({
          enabled: data.profile.enabled,
          main_pool_id: data.profile.main_pool_id,
          max_fallbacks: data.profile.max_fallbacks,
          pools: data.profile.pools,
        }),
      });
      setData((current) => current ? { ...current, profile: response.profile } : current);
      toast.success("Free Teamのルーティング設定を保存しました");
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "ルーティング設定を保存できませんでした"));
    } finally {
      setSavingProfile(false);
    }
  };

  const saveOpenRouterTier = async () => {
    setSavingOpenRouterTier(true);
    let tierSaved = false;
    try {
      const response = await pyFetch<{ profile: FreeTeamProfile }>("/free-team/settings", {
        method: "PUT",
        body: JSON.stringify({
          openrouter_free_tier: openRouterTierDraft ?? data?.profile.openrouter_free_tier ?? 1000,
        }),
      });
      tierSaved = true;
      setData((current) => current ? { ...current, profile: response.profile } : current);
      setOpenRouterTierDraft(null);
      const usage = await pyFetch<Pick<FreeTeamResponse, "quota_pools">>("/free-team/usage");
      setData((current) => current ? { ...current, ...usage } : current);
      toast.success("OpenRouter の無料枠の区分を保存しました");
    } catch (error) {
      toast.error(
        tierSaved
          ? "OpenRouter の無料枠の区分は保存しましたが、上限の状態を読み直せませんでした"
          : describeSettingsSaveError(error, "OpenRouter の無料枠の区分を保存できませんでした"),
      );
    } finally {
      setSavingOpenRouterTier(false);
    }
  };

  const refreshOpenRouter = async () => {
    setRefreshingOpenRouter(true);
    try {
      const response = await pyFetch<{ count: number }>("/free-team/openrouter/refresh", { method: "POST" });
      toast.success(`OpenRouterの無料候補を${response.count}件更新しました`);
      await load();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "OpenRouter候補を更新できませんでした"));
    } finally {
      setRefreshingOpenRouter(false);
    }
  };

  if (loading) {
    return <div className="flex items-center gap-2 rounded-md border p-3 text-xs text-muted-foreground"><Loader2 className="size-3 animate-spin" />Free Team設定を取得中...</div>;
  }
  if (!data) {
    // A failed read shows as failed (with a retry), never as an empty or default Free Team.
    return <div role="alert" className="flex flex-wrap items-center gap-2 rounded-md border border-destructive/40 p-3 text-xs text-destructive">
      {loadError ?? "Free Team設定を読み込めませんでした"}
      <Button size="xs" variant="outline" onClick={() => void load()}>再読み込み</Button>
    </div>;
  }

  const updateProfile = (patch: Partial<FreeTeamProfile>) => {
    setData((current) => current ? { ...current, profile: { ...current.profile, ...patch } } : current);
  };

  return (
    <div className="min-w-0 space-y-4 rounded-md border border-emerald-500/40 bg-emerald-500/5 p-3" data-testid="free-team-settings">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="inline-flex items-center gap-1 text-sm font-medium">
            <ShieldCheck className="size-4 text-emerald-600" />
            {quotaOnly ? "共有予算" : "Free Team"}
            <HelpPopover label={quotaOnly ? "共有予算" : "Free Team"}>
              {quotaOnly ? (
                <p>1日の停止上限と安全の余裕を、各プールの行で保存します。</p>
              ) : (
                <>
                  <p>無料API枠を優先し、予約できない場合だけプロモーション・CLIへ移ります。通常課金への自動移行は行いません。</p>
                  <p>Sol 系は 970,000、Luna 系は 9,970,000 トークン/日で止まるのが初期値です。組織全体の同じモデル群で共有し、毎日 00:00 UTC にリセットします。未確認の資格情報を有効にしても API は実行されません。</p>
                  <p>計画・作業・レビューのモデルと推論の強さは、設定 → 言語モデル → モデル と エージェント編成 で決めます。</p>
                </>
              )}
            </HelpPopover>
          </div>
        </div>
        {!quotaOnly && <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => void refreshOpenRouter()} disabled={refreshingOpenRouter}>
            <RefreshCcw className={`mr-1 size-3 ${refreshingOpenRouter ? "animate-spin" : ""}`} />OpenRouter の無料モデルを更新
          </Button>
          <Button size="sm" onClick={() => void saveProfile()} disabled={savingProfile}>
            {savingProfile ? <Loader2 className="mr-1 size-3 animate-spin" /> : <Save className="mr-1 size-3" />}ルーティングを保存
          </Button>
        </div>}
      </div>

      {!quotaOnly && <SettingsToggleField
        label="Free Teamを有効化"
        checked={data.profile.enabled}
        onCheckedChange={(checked) => updateProfile({ enabled: checked })}
      />}
      {!quotaOnly && <div className="grid gap-3 sm:grid-cols-3">
        <label className="space-y-1 text-xs"><span className="text-muted-foreground">メインプール</span><AppSelect value={data.profile.main_pool_id} onChange={(event) => updateProfile({ main_pool_id: event.target.value })} className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm">{poolIds.map((id) => <option key={id} value={id}>{FREE_TEAM_POOL_LABELS[id] ?? id}</option>)}</AppSelect></label>
        <label className="space-y-1 text-xs"><span className="text-muted-foreground">最大フォールバック回数</span><Input type="number" min={0} max={10} value={data.profile.max_fallbacks} onChange={(event) => updateProfile({ max_fallbacks: Number(event.target.value) })} className="h-8" /></label>
        <div className="space-y-1 text-xs"><span className="text-muted-foreground">超過時の動作</span><div className="flex h-8 items-center"><Badge variant="outline">停止（有料移行なし）</Badge></div></div>
      </div>}

      <div className="space-y-1 rounded border p-2 text-xs" role="status">
        <p>OpenAI無料枠: {data.verification?.status === "verified" ? "確認済み" : "確認待ち（API実行停止）"}</p>
        <p>{data.verification?.status === "verified" && !data.verification.stop_reason ? "対象組織・Projectの確認情報に基づき最大予約量を確認します" : stopReasonLabel(data.verification?.stop_reason || "complimentary_unverified") || data.verification?.stop_reason}</p>
        <p className="text-muted-foreground">OpenAI はローカルの台帳と、組織全体の使用量の実績（OpenAI の集計）の大きい方で残りを判定します。実績が未取得・古い場合は状態に応じた安全余裕を適用します。使用量の分からない予約は精算できるものを照合し、集計期間の終了後は猶予を置いて解放します。</p>
      </div>

      <OpenRouterQuotaObservation key={data.profile.openrouter_free_tier ?? 1000} />

      <GeminiCreditPanel quota={data.quota_pools.find((quota) => quota.id === "gemini-promo-monthly-usd")} onChanged={reloadUsage} />

      <section className="space-y-2 rounded border p-2">
        <div className="inline-flex items-center gap-1 text-xs font-medium">
          OpenRouter の無料枠の区分
          <HelpPopover label="OpenRouter の無料枠の区分">
            OpenRouter 側で決まる 1 日の回数の区分です。実際の上限は「ローカルの 1 日の停止上限」と「区分の上限から安全の余裕 2 回を引いた値」の小さい方です。区分を変えても、既存の停止上限・上限・安全の設定は書き換えません。OpenRouter の無料枠は 1 分に 20 回まで、毎日 00:00 UTC にリセットします。1 日 1000 回の区分は、累計 10 USD 購入済みのアカウント向けです。
          </HelpPopover>
        </div>
        <label className="block max-w-xs space-y-1 text-xs text-muted-foreground">
          <span>アカウントの区分</span>
          <AppSelect
            aria-label="OpenRouter の無料枠の区分"
            value={String(openRouterTierDraft ?? data.profile.openrouter_free_tier ?? 1000)}
            onValueChange={(value) => setOpenRouterTierDraft(Number(value) as 50 | 1000)}
            className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm"
          >
            <option value="50">1日 50 回</option>
            <option value="1000">1日 1000 回（累計 10 USD 購入済み）</option>
          </AppSelect>
        </label>
        <Button size="sm" variant="outline" onClick={() => void saveOpenRouterTier()} disabled={savingOpenRouterTier}>
          {savingOpenRouterTier ? <Loader2 className="mr-1 size-3 animate-spin" /> : <Save className="mr-1 size-3" />}
          OpenRouter の区分を保存
        </Button>
      </section>

      <OpenAIConfirmationPanel onChanged={reloadUsage} />

      {!quotaOnly && <>
      <HiapiCampaignSettings summaryOnly />
      <section className="space-y-2">
        <div className="text-xs font-medium">認証情報</div>
        <div className="grid gap-2 lg:grid-cols-2">
          {data.credentials
            .filter((credential) => credential.id !== "openai-complimentary")
            .map((credential) => (
            <div key={credential.id} className="space-y-2 rounded border p-2">
              <div className="flex items-center justify-between gap-2"><div className="flex items-start gap-2"><SettingsSwitch label={`${credential.display_name}を有効化`} checked={credential.enabled} onCheckedChange={(checked) => setData((current) => current ? { ...current, credentials: current.credentials.map((item) => item.id === credential.id ? { ...item, enabled: checked } : item) } : current)} /><div title={credential.id}><div className="text-xs font-medium">{credential.display_name}</div><div className="text-xs text-muted-foreground">{BILLING_MODE_LABELS[credential.billing_mode] ?? credential.billing_mode}{credential.status && credential.status !== "ready" ? ` · ${freeTeamStatusLabel(credential.status) ?? credential.status}` : ""}</div></div></div><Badge variant={credential.configured ? "default" : "outline"}>{credential.configured ? "設定済み" : "未設定"}</Badge></div>
              <div className="flex gap-2"><Input aria-label={`${credential.display_name}のAPIキー`} type="password" value={apiKeys[credential.id] || ""} onChange={(event) => setApiKeys((current) => ({ ...current, [credential.id]: event.target.value }))} placeholder={credential.provider.endsWith("-cli") ? "CLI認証を使用" : "新しいAPIキー（空なら維持）"} disabled={credential.provider.endsWith("-cli")} className="h-8" /><Button size="sm" variant="outline" onClick={() => void saveCredential(credential)}>保存</Button></div>
            </div>
            ))}
        </div>
      </section>

      <section className="space-y-2">
        <div className="text-xs font-medium">候補モデル</div>
        <div className="space-y-2">
          {data.candidates.map((candidate) => {
            const draft = candidateDrafts[candidate.id] ?? {};
            const label = labelOf(candidate.provider, candidate.model);
            return <Row key={candidate.id} testId={`free-team-candidate-${candidate.id}`}
              summary={<>
                <SettingsSwitch label={`${candidate.id}を有効化`} checked={draft.enabled ?? candidate.enabled} onCheckedChange={(checked) => setCandidateDrafts((current) => ({ ...current, [candidate.id]: { ...current[candidate.id], enabled: checked } }))} />
                <span className="min-w-0 truncate text-xs font-medium">{label.provider} · {label.model ?? <span className="font-mono font-normal text-muted-foreground" title={MODEL_ID_ONLY_TITLE}>{candidate.model}</span>}</span>
                <span className="text-xs">{freeTeamStatusLabel(candidate.status) ?? candidate.status}{candidate.cooldown_until ? `（${formatJaDateTime(candidate.cooldown_until)} まで）` : ""}</span>
              </>}>
              <div className="grid min-w-0 gap-2 sm:grid-cols-2 lg:grid-cols-[minmax(0,1fr)_6rem_7rem_7rem_auto] lg:items-end">
                <label className="space-y-1 text-xs text-muted-foreground"><span>モデル <MutedId>{candidate.id}</MutedId></span><Input aria-label={`${candidate.id}のmodel`} value={draft.model ?? candidate.model} onChange={(event) => setCandidateDrafts((current) => ({ ...current, [candidate.id]: { ...current[candidate.id], model: event.target.value } }))} className="h-8" /></label>
                <label className="space-y-1 text-xs text-muted-foreground"><span>優先順位</span><Input type="number" value={draft.priority ?? candidate.priority} onChange={(event) => setCandidateDrafts((current) => ({ ...current, [candidate.id]: { ...current[candidate.id], priority: Number(event.target.value) } }))} className="h-8" /></label>
                <label className="space-y-1 text-xs text-muted-foreground"><span>推論の強さ</span><Input aria-label={`${candidate.id}のeffort`} value={draft.effort ?? candidate.effort ?? ""} onChange={(event) => setCandidateDrafts((current) => ({ ...current, [candidate.id]: { ...current[candidate.id], effort: event.target.value } }))} className="h-8" /></label>
                <label className="space-y-1 text-xs text-muted-foreground"><span>最大出力トークン数</span><Input type="number" min={1} value={draft.max_output_tokens ?? candidate.max_output_tokens} onChange={(event) => setCandidateDrafts((current) => ({ ...current, [candidate.id]: { ...current[candidate.id], max_output_tokens: Number(event.target.value) } }))} className="h-8" /></label>
                <Button size="sm" variant="outline" onClick={() => void saveCandidate(candidate)}>保存</Button>
              </div>
            </Row>;
          })}
        </div>
      </section>

      </>}
      <section className="space-y-2">
        <div className="text-xs font-medium">OpenAI 組織の今日の使用量（UTC）</div>
        <div className="grid gap-2 sm:grid-cols-2">
          {(["sol", "luna"] as const).map((name) => {
            const group = data.openai_usage_actual?.groups?.[name];
            const isCurrent = group?.actual_usage_state === "ok" && group.source === "openai_usage_api";
            return (
              <div key={name} className="rounded border p-2 text-xs" role="status">
                <div className="font-medium">{name === "sol" ? "Sol 系" : "Luna 系"}</div>
                {isCurrent ? (
                  <div>残 {formatQuotaAmount(Math.max(0, group.limit - (group.actual_usage ?? 0)), "total_tokens")}（使用 {compactNumber(group.actual_usage ?? 0)} / 上限 {compactNumber(group.limit)}）</div>
                ) : (
                  <div>実績未取得（{freeTeamStatusLabel(group?.actual_usage_state ?? "unavailable") ?? group?.actual_usage_state}） · 上限 {formatQuotaAmount(group?.limit ?? 0, "total_tokens")}</div>
                )}
                <div className="text-xs text-muted-foreground">取得時刻: {isCurrent ? formatJaDateTime(group.last_synced_at) || "不明" : "不明"}</div>
                {isCurrent && (group.external_usage_estimate ?? 0) > 0 && (
                  <div className="text-xs">AoiTalk 外を含む差分推定: {formatQuotaAmount(group.external_usage_estimate ?? 0, "total_tokens")}</div>
                )}
              </div>
            );
          })}
        </div>
      </section>
      <section className="space-y-2">
        <div className="text-xs font-medium">使用量の上限（プールごと）</div>
        <div className="space-y-2">
          <div className="hidden grid-cols-[minmax(0,1fr)_7rem_9rem_9rem] gap-2 px-2 text-xs text-muted-foreground sm:grid" aria-hidden><span>名前</span><span>状態</span><span>残</span><span>次のリセット</span></div>
          {sortQuotaPools(data.quota_pools, poolNames).map((quota) => {
            const draft = quotaDrafts[quota.id] ?? {};
            const state = quota.stop_reason ? "停止中" : quota.availability_state === "provider_managed" ? "提供元が管理" : freeTeamStatusLabel(quota.status) ?? "使える";
            return (
              <Row key={quota.id} defaultOpen={quotaOnly} testId={`free-team-pool-${quota.id}`}
                summary={<span className="grid min-w-0 flex-1 gap-1 sm:grid-cols-[minmax(0,1fr)_7rem_9rem_9rem] sm:items-center">
                  <span className="min-w-0 truncate text-xs font-medium" title={quota.id}>{poolName(quota.id) ?? <MutedId>{quota.id}</MutedId>}</span>
                  <span className={quota.stop_reason ? "text-xs text-destructive" : "text-xs"}>{state}</span>
                  <span className="text-xs">{quota.availability_state === "provider_managed" ? "上限未取得" : quotaPoolAmount({ ...quota, stop_reason: null }) ?? "—"}</span>
                  <span className="text-xs text-muted-foreground">{formatJaDateTime(quota.window_end) || "なし"}</span>
                </span>}>
              <div className={quotaOnly ? "grid gap-2 sm:grid-cols-2 lg:grid-cols-4" : "grid min-w-0 gap-2 sm:grid-cols-2 md:grid-cols-4 md:items-end"}>
                <div>
                  <div className="text-xs text-muted-foreground"><MutedId>{quota.id}</MutedId> · {quota.model_group ? `${quota.model_group} 系で共有 · ` : ""}{QUOTA_METRIC_LABELS[quota.metric_type] ?? quota.metric_type} · 提供元との同期 {formatJaDateTime(quota.last_provider_sync_at) || "未実行"}</div>
                  <div id={`${panelId}-${quota.id}-effective-cap`} aria-label={`${quota.id}の実効日次停止cap`} className="text-xs">
                    現在の停止上限: {quota.availability_state === "provider_managed" ? "提供元が管理（上限は未取得）" : formatQuotaAmount(quota.effective_daily_cap ?? quota.daily_cap ?? dailyCap(quota), quota.metric_type)}
                    {quota.cap_restriction_reason === "usage_tier" && <div>利用 Tier（{USAGE_TIER_LABELS[quota.usage_tier ?? ""] ?? quota.usage_tier}）による上限制限</div>}
                  </div>
                  {(quota.provider_external_delta ?? 0) > 0 && <div className="text-xs">外部観測分 {formatQuotaAmount(quota.provider_external_delta ?? 0, quota.metric_type)} を残量から控除</div>}
                  <div className="text-xs" role="status">停止理由: {quota.stop_reason ? stopReasonLabel(quota.stop_reason) || quota.stop_reason : quota.availability_state === "provider_managed" ? "なし（提供元が管理）" : "なし（最大予約量を事前確認）"}</div>
                </div>
                <div className="text-xs"><span className="block text-xs text-muted-foreground">使用済み</span>{formatQuotaAmount(quota.consumed, quota.metric_type)}</div>
                <div className="text-xs"><span className="block text-xs text-muted-foreground">予約中</span>{formatQuotaAmount(quota.reserved, quota.metric_type)}</div>
                <div className="text-xs">{quota.availability_state === "provider_managed" ? "上限未取得" : `残 ${formatQuotaAmount(quota.available ?? 0, quota.metric_type)}`}{quota.id === "gemini-promo-monthly-usd" ? <span className="block text-muted-foreground">ローカル台帳の値です（Google の実クレジットは未確認）</span> : null}</div>
                <label className="space-y-1 text-xs text-muted-foreground"><span>{quota.id === "openrouter-free-rpd" ? "ローカル上限" : "上限"}</span><Input aria-label={`${quota.id}の上限`} type="number" min={0} value={draft.limit ?? (quota.availability_state === "provider_managed" ? "" : quota.limit)} placeholder={quota.availability_state === "provider_managed" ? "提供元が管理" : undefined} onChange={(event) => setQuotaDrafts((current) => ({ ...current, [quota.id]: { ...current[quota.id], limit: event.target.value === "" ? undefined : Number(event.target.value) } }))} className="h-8" /></label>
                {(quota.availability_state !== "provider_managed" || draft.limit !== undefined) && <label className="space-y-1 text-xs text-muted-foreground"><span>{quota.id === "openrouter-free-rpd" ? "1日の停止上限（ローカル）" : "1日の停止上限（設定値）"}</span><Input aria-label={`${quota.id}の日次停止cap`} aria-describedby={`${panelId}-${quota.id}-effective-cap`} type="number" min={0} max={quota.id === "openrouter-free-rpd" ? Math.max(0, (draft.limit ?? quota.limit) - 2) : draft.limit ?? quota.limit} value={draft.daily_cap ?? dailyCap(quota)} onChange={(event) => setQuotaDrafts((current) => ({ ...current, [quota.id]: { ...current[quota.id], daily_cap: Number(event.target.value), safety_margin_ratio: 0, safety_margin_units: (current[quota.id]?.limit ?? quota.limit) - Number(event.target.value) } }))} className="h-8" /></label>}
                {quota.id !== "openrouter-free-rpd" && <label className="space-y-1 text-xs text-muted-foreground"><span>安全の余裕（割合）</span><Input aria-label={`${quota.id}の安全率`} type="number" min={0} max={1} step={0.01} value={draft.safety_margin_ratio ?? quota.safety_margin_ratio} onChange={(event) => setQuotaDrafts((current) => ({ ...current, [quota.id]: { ...current[quota.id], safety_margin_ratio: Number(event.target.value), daily_cap: undefined } }))} className="h-8" /></label>}
                {quota.id !== "openrouter-free-rpd" && <label className="space-y-1 text-xs text-muted-foreground"><span>安全の余裕（量）</span><Input aria-label={`${quota.id}の安全量`} type="number" min={0} value={draft.safety_margin_units ?? quota.safety_margin_units} onChange={(event) => setQuotaDrafts((current) => ({ ...current, [quota.id]: { ...current[quota.id], safety_margin_units: Number(event.target.value), daily_cap: undefined } }))} className="h-8" /></label>}
                {quota.id === "gemini-promo-monthly-usd" && <label className="space-y-1 text-xs text-muted-foreground"><span>ローカル台帳の区分 ID（Google の実クレジットではありません）</span><Input aria-label="ローカル台帳の区分 ID（Google の実クレジットではありません）" type="text" maxLength={100} placeholder="自動（未設定時）: freeteam-gemini-promo" value={draft.billing_scope_id ?? quota.reset_policy?.billing_scope_id ?? ""} onChange={(event) => setQuotaDrafts((current) => ({ ...current, [quota.id]: { ...current[quota.id], billing_scope_id: event.target.value } }))} className="h-8" /><span className="block">空欄なら今の設定のまま。未設定なら自動で決めます</span></label>}
                <Button size="sm" variant="outline" onClick={() => void saveQuota(quota)}>予算を保存</Button>
              </div>
              </Row>
            );
          })}
        </div>
      </section>
    </div>
  );
}
