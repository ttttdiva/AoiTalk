"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { isChatUsableModel } from "@/lib/model-purpose";
import { getLlmModelCatalog, type LlmModelCatalogResponse } from "@/lib/chat-api";
import { AgentApiError, agentApi, agentKey, agentRequest, type AgentModelOverrides, type AgentRecord } from "@/lib/agents-api";
import { getModelEffortOptionsFromCatalog } from "@/lib/chat-session-route";
import { filterAvailableProviders, filterVisibleProviders } from "@/lib/llm-provider-visibility";
import { hasRouteBilling, parseBillingModelValue } from "@/lib/model-role-billing";
import type { ModelRoute } from "@/lib/model-roles-api";
import { effortLabel } from "@/lib/effort-labels";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";
import { withoutPrimaryRoute } from "@/components/settings/agent-graph/agent-graph-model";
import type {
  ChatModelPickerAuto,
  ChatModelPickerEffort,
  ChatModelPickerProps,
  ChatPickerModelRegion,
} from "@/components/chat/chat-model-picker";

type RevisionMetadata = { id: string; version: number; model_overrides?: AgentModelOverrides | null; effective_model_routes?: { chat?: { route: ModelRoute | null; source: string } } };
type Snapshot = { agent: AgentRecord; revision: RevisionMetadata; catalog: LlmModelCatalogResponse };
type Draft = { provider: string; model: string; effort: string; billing?: "paid" };
type Pending = { key: string; body: { version: number; idempotency_key: string; model_overrides: AgentModelOverrides }; route: ModelRoute | null; clear: boolean };

async function revisionList(agentId: string) {
  const response = await agentRequest<{ revisions: RevisionMetadata[] }>(`/api/agents/${encodeURIComponent(agentId)}/revisions`);
  return response.revisions;
}

function toDraft(revision: RevisionMetadata): Draft {
  const route = revision.model_overrides?.chat?.routes[0] ?? revision.effective_model_routes?.chat?.route;
  return route?.kind === "llm"
    ? { provider: route.provider, model: route.model, effort: route.effort ?? "", ...(route.billing === "paid" ? { billing: "paid" as const } : {}) }
    : { provider: "", model: "", effort: "" };
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).flatMap(([key, item]) =>
    item == null && ["effort", "allow_paid_fallback", "fallback_on"].includes(key) ? [] : [[key, canonical(item)]],
  ));
}

export type AgentChatModelRoute = {
  providers: ChatModelPickerProps["providers"];
  modelsFor: ChatModelPickerProps["modelsFor"];
  selection: ChatModelPickerProps["selection"];
  onSelect: (provider: string, value: string) => Promise<boolean>;
  effort: ChatModelPickerEffort;
  status: "ready" | "loading" | "error";
  modelRegion: ChatPickerModelRegion;
  /** The 「全体の決まりに従う（指定を外す）」 row, in the picker's auto slot. */
  clearSpec: ChatModelPickerAuto;
  scopeNote: string;
  saving: boolean;
  error: string | null;
  errorProvider: string | null;
  retry: (() => void) | undefined;
  reload: () => void;
  poolLabel: string | null;
  hasOwnModel: boolean;
};

/**
 * The model side of the unified picker for an Agent-bound conversation,
 * cut out of the old ChatAgentModelSettings: picking a model or an effort
 * saves once, right away, keeping routes[1..] and the other roles, with
 * read-back verification. Version conflicts are only HTTP 409 or a
 * read-back mismatch (a newer revision exists); 422 keeps the server's
 * own reason (paid-use refusal, validation) as before.
 */
export function useAgentChatModelRoute(agentId: string, pickerOpenRef?: { current: boolean }): AgentChatModelRoute {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorProvider, setErrorProvider] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const pending = useRef<Pending | null>(null);
  const saveRef = useRef<((route: ModelRoute | null, clear?: boolean) => Promise<boolean>) | null>(null);
  const conflictError = useRef<string | null>(null);
  const alive = useRef(true);
  const generation = useRef(0);

  useEffect(() => {
    alive.current = true;
    const gen = ++generation.current;
    let cancelled = false;
    async function load() {
      try {
        const [agent, revisions, catalog] = await Promise.all([
          agentApi.get(agentId), revisionList(agentId), getLlmModelCatalog(),
        ]);
        const revision = revisions.reduce<RevisionMetadata | null>((latest, item) => !latest || item.version > latest.version ? item : latest, null);
        if (!revision) throw new Error("Agent revision が見つかりません");
        if (cancelled || generation.current !== gen) return;
        setSnapshot({ agent: agent.agent, revision, catalog });
        // A version conflict reloads the latest revision, but its message
        // must survive that reload (the user has to pick again).
        setError(conflictError.current);
        if (!conflictError.current) setErrorProvider(null);
      } catch (cause) {
        if (!cancelled && generation.current === gen) {
          conflictError.current = null;
          setError(describeSettingsSaveError(cause, "Agent設定を取得できませんでした"));
          setErrorProvider(null);
        }
      }
    }
    void load();
    return () => { cancelled = true; alive.current = false; };
  }, [agentId, refresh]);

  const providers = useMemo(() => filterVisibleProviders(
    filterAvailableProviders(snapshot?.catalog.providers ?? [], snapshot?.catalog.deployment),
    snapshot?.catalog.provider_visibility,
  ).filter(p => p.selection_kind !== "routing_profile" && p.chat_status?.selectable !== false), [snapshot]);

  const modelsFor = useCallback((providerId: string) => {
    const provider = providers.find(p => p.id === providerId);
    return (provider?.chat_models ?? provider?.models ?? []).filter(m => m.selection_kind !== "routing_profile" && isChatUsableModel(m));
  }, [providers]);

  const saved: Draft = snapshot ? toDraft(snapshot.revision) : { provider: "", model: "", effort: "" };
  const firstRoute = snapshot?.revision.model_overrides?.chat?.routes[0] ?? snapshot?.revision.effective_model_routes?.chat?.route;
  const poolLabel = firstRoute?.kind === "pool" ? `プール: ${firstRoute.pool_id}` : null;
  const hasOwnModel = Boolean(snapshot?.revision.model_overrides?.chat?.routes?.length);
  const fixedReason = !snapshot
    ? null
    : snapshot.agent.state !== "active"
      ? "この Agent は停止中のため変更できません"
      : snapshot.catalog.deployment?.fixed === true
        ? "固定配備のため変更できません"
        : null;

  const buildOverrides = useCallback((route: ModelRoute | null, clear: boolean): AgentModelOverrides | undefined => {
    if (!snapshot) return undefined;
    const prior = Object.fromEntries(Object.entries(snapshot.revision.model_overrides ?? {}).map(([role, block]) => {
      if (!block || typeof block !== "object") return [role, block];
      const copy = { ...block };
      if (copy.allow_paid_fallback == null) delete copy.allow_paid_fallback;
      return [role, copy];
    })) as AgentModelOverrides;
    if (clear) return withoutPrimaryRoute(prior, snapshot.revision.model_overrides);
    if (!route) return undefined;
    const chat = prior.chat;
    return { ...prior, chat: { ...chat, routes: [route, ...(chat?.routes.slice(1) ?? [])] } };
  }, [snapshot]);

  const save = useCallback(async (route: ModelRoute | null, clear = false): Promise<boolean> => {
    if (!snapshot || saving) return false;
    const model_overrides = buildOverrides(route, clear);
    if (!model_overrides) return clear ? true : false; // already following the global rules: nothing to send
    const body = { version: snapshot.revision.version + 1, idempotency_key: agentKey(), model_overrides };
    if (pending.current && JSON.stringify(pending.current.body.model_overrides) !== JSON.stringify(model_overrides)) {
      // A different change while an earlier save is unconfirmed: refuse it
      // (the old settings UI did the same) instead of mixing the two.
      setError("前回の保存結果が未確認です。再試行してください。");
      return false;
    }
    const intent = pending.current ?? { key: body.idempotency_key, body, route, clear };
    pending.current = intent;
    setSaving(true); setError(null); setErrorProvider(null);
    try {
      const result = await agentRequest<{ revision: RevisionMetadata }>(`/api/agents/${encodeURIComponent(agentId)}/revisions`, "POST", intent.body);
      const revisions = await revisionList(agentId);
      const confirmed = revisions.find(r => r.id === result.revision.id && r.version === intent.body.version);
      const newerExists = revisions.some(r => r.version > intent.body.version);
      const actual = confirmed?.model_overrides?.chat?.routes[0];
      const routeMatches = clear
        ? !confirmed?.model_overrides?.chat?.routes?.length
        : intent.route == null
          ? !actual
          : Boolean(actual && actual.kind === "llm" && intent.route.kind === "llm" && actual.provider === intent.route.provider && actual.model === intent.route.model && (actual.effort ?? "") === (intent.route.effort ?? "") && (actual.billing === "paid") === (intent.route.billing === "paid"));
      if (!confirmed || newerExists || !routeMatches || JSON.stringify(canonical(confirmed.model_overrides)) !== JSON.stringify(canonical(intent.body.model_overrides))) {
        // Version conflict (409 / read-back mismatch only): reload the
        // latest revision and ask for a fresh pick; never resend blindly.
        pending.current = null;
        if (alive.current) {
          conflictError.current = "別の画面で Agent の設定が変わりました。最新を読み込みました。もう一度選んでください";
          setError(conflictError.current);
          setErrorProvider(null);
          setSnapshot(null);
          setRefresh(x => x + 1);
        }
        return false;
      }
      if (!alive.current) return true;
      pending.current = null;
      conflictError.current = null;
      setErrorProvider(null);
      setSnapshot({ ...snapshot, revision: confirmed });
      return true;
    } catch (cause) {
      const message = cause instanceof AgentApiError && cause.status === 409
        ? "別の画面で Agent の設定が変わりました。最新を読み込みました。もう一度選んでください"
        : cause instanceof AgentApiError && cause.reason
          ? cause.reason
          : cause instanceof AgentApiError && cause.status === 422
            ? "入力内容または既存のAgent職務設定を確認してください。モデルだけの保存ではツール・委任設定を変更できません。"
            : describeSettingsSaveError(cause, "保存できませんでした");
      const isConflict = cause instanceof AgentApiError && cause.status === 409;
      // 確定したエラー（サーバーが 4xx で応答したもの）は再送しても結果が
      // 変わらないため pending を外し、別のモデルを選び直せるようにする。
      // 未確認のままにするのは、応答が届かなかった場合だけ。
      const determined = cause instanceof AgentApiError && cause.status >= 400 && cause.status < 500;
      if (isConflict) {
        pending.current = null;
        conflictError.current = message;
        if (alive.current) { setErrorProvider(null); setSnapshot(null); setRefresh(x => x + 1); }
      } else if (determined) {
        pending.current = null;
      }
      if (alive.current) {
        setError(message);
        setErrorProvider(!isConflict && route?.kind === "llm" ? route.provider : null);
        // 窓が開いている間は panelError が同じ失敗を出すのでトーストは出さない
        // （二重表示の防止）。409 の競合も再試行トーストは出さない。
        // The picker may already be closed (effort save): surface the
        // failure as a toast with the same-idempotency-key retry.
        if (!isConflict && !pickerOpenRef?.current) {
          toast.error(message, determined
            ? {}
            : { action: { label: "再試行", onClick: () => { void saveRef.current?.(route, clear); } } });
        }
      }
      return false;
    } finally { if (alive.current) setSaving(false); }
  }, [agentId, buildOverrides, pickerOpenRef, saving, snapshot]);

  useEffect(() => {
    saveRef.current = save;
  }, [save]);

  const onSelect = useCallback(async (provider: string, value: string): Promise<boolean> => {
    if (!snapshot || fixedReason) return false;
    const { model, billing } = parseBillingModelValue(value);
    // Carry the current effort over when the new model supports it.
    const options = getModelEffortOptionsFromCatalog(snapshot.catalog, provider, model);
    const effort = saved.effort && options.includes(saved.effort) ? saved.effort : "";
    const route: ModelRoute = { kind: "llm", provider, model, ...(effort ? { effort } : {}), ...(billing === "paid" && hasRouteBilling(provider) ? { billing: "paid" as const } : {}) };
    return save(route);
  }, [fixedReason, save, saved.effort, snapshot]);

  const effortOptionsForSaved = snapshot ? getModelEffortOptionsFromCatalog(snapshot.catalog, saved.provider, saved.model) : [];
  const effort: ChatModelPickerEffort = {
    options: [
      { value: "", label: "既定" },
      ...effortOptionsForSaved.map((value) => ({ value, label: effortLabel(value) })),
    ],
    value: saved.effort,
    unsupported: Boolean(snapshot && saved.provider && saved.model && effortOptionsForSaved.length === 0),
    disabled: saving || Boolean(fixedReason) || !snapshot,
    pending: !snapshot,
    onChange: (value: string) => {
      if (!snapshot || value === saved.effort) return;
      const route: ModelRoute = { kind: "llm", provider: saved.provider, model: saved.model, ...(value ? { effort: value } : {}), ...(saved.billing === "paid" && hasRouteBilling(saved.provider) ? { billing: "paid" as const } : {}) };
      void save(route);
    },
  };

  const clearSpec: ChatModelPickerAuto = {
    active: !hasOwnModel,
    label: "全体の決まりに従う（指定を外す）",
    onPick: () => { void save(null, true); },
  };

  const retry = useCallback(() => {
    const intent = pending.current;
    if (intent) void save(intent.route, intent.clear);
    else setRefresh(x => x + 1);
  }, [save]);

  return {
    providers,
    modelsFor,
    selection: saved.provider && saved.model
      ? { provider: saved.provider, model: saved.model, billing: saved.billing ?? null }
      : null,
    onSelect,
    effort,
    status: snapshot ? "ready" : error ? "error" : "loading",
    modelRegion: fixedReason
      ? { kind: "fixed", summary: fixedReason }
      : !snapshot && error
        ? { kind: "status", message: error, tone: "error", onRetry: () => setRefresh(x => x + 1) }
        : !snapshot
          ? { kind: "status", message: "Agent のモデルを読み込んでいます…", tone: "loading" }
          : { kind: "picker" },
    clearSpec,
    scopeNote: poolLabel ? `Agent の設定 ・ ${poolLabel}` : "Agent の設定（決めたときに保存します）",
    saving,
    error,
    errorProvider,
    retry: error ? retry : undefined,
    reload: () => { pending.current = null; conflictError.current = null; setErrorProvider(null); setSnapshot(null); setRefresh(x => x + 1); },
    poolLabel,
    hasOwnModel,
  };
}
