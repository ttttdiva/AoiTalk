"use client";

import { useState } from "react";
import useSWR from "swr";
import type { components } from "@/lib/api-types.gen";
import { AppSelect } from "@/components/ui/app-select";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { pyFetch, type LlamaCppModelRootState } from "./llm-model-section-types";
import { describeSettingsReadError, describeSettingsSaveError } from "./settings-connection";

type DecisionState = components["schemas"]["DecisionSettingsResponse"];

const DECISION_PATH = "/llm/decision";
const MODEL_ROOT_PATH = "/llm/llama-cpp/model-root";
const STATUS_LABELS: Record<DecisionState["local_status"], string> = {
  stopped: "停止中",
  downloading: "ダウンロード中",
  starting: "起動中",
  running: "実行中",
  error: "エラー",
};
const RUNTIME_ERRORS: Record<string, string> = {
  torchcast_model_root_invalid: "外部モデル保存先を確認してください。",
  torchcast_model_disk_full: "モデル保存先の空き容量が足りません。",
  torchcast_model_download_failed: "Torchcast の取得に失敗しました。準備ログを確認してください。",
  torchcast_model_integrity_failed: "Torchcast のファイル整合性を確認できませんでした。",
  torchcast_runtime_start_failed: "Torchcast GPU サーバーを起動できませんでした。",
  torchcast_runtime_exited: "Torchcast GPU サーバーが終了しました。サーバーログを確認してください。",
  torchcast_runtime_incompatible: "Torchcast の判定機能を確認できませんでした。",
  torchcast_runtime_start_timeout: "Torchcast の起動がタイムアウトしました。",
  d1_model_root_invalid: "モデル保存先を確認してください。",
  d1_model_disk_full: "モデル保存先の空き容量が足りません。",
  d1_model_download_failed: "公式モデルをダウンロードできませんでした。",
  d1_model_integrity_failed: "モデルファイルのサイズまたはチェックサムを確認できませんでした。",
  d1_runtime_required: "d1-2B に対応した llama-server（b11960 以降）が必要です。",
  d1_runtime_setup_failed: "対応する llama-server をセットアップできませんでした。",
  d1_runtime_start_failed: "llama-server を起動できませんでした。",
  d1_runtime_exited: "llama-server が終了しました。",
  d1_runtime_incompatible: "起動した llama-server で d1-2B の判定機能を確認できませんでした。",
  d1_runtime_start_timeout: "llama-server の準備に時間がかかりすぎています。",
};

export function DecisionModelSettingsSection() {
  const { data: decision, error: readError, mutate: mutateDecision, isValidating } = useSWR<DecisionState>(
    DECISION_PATH,
    (path: string) => pyFetch<DecisionState>(path, { cache: "no-store" }),
    {
      shouldRetryOnError: false,
      refreshInterval: (state) => {
        if (state?.local_status === "downloading" || state?.local_status === "starting") return 1000;
        return state?.local_status === "running" ? 5000 : 0;
      },
      dedupingInterval: 0,
    },
  );
  const localSelected = decision?.provider === "d1-2b" || decision?.provider === "torchcast-decision-4b-v1.3";
  const localLabel = decision?.provider === "torchcast-decision-4b-v1.3" ? "Torchcast Decision 4B" : "d1-2B";
  const localActive = decision?.local_status === "downloading" || decision?.local_status === "starting" || decision?.local_status === "running";
  const { data: root, error: rootReadError, mutate: mutateRoot, isLoading: rootLoading } = useSWR<LlamaCppModelRootState>(
    localSelected ? MODEL_ROOT_PATH : null,
    (path: string) => pyFetch<LlamaCppModelRootState>(path, { cache: "no-store" }),
    { shouldRetryOnError: false },
  );
  const [pending, setPending] = useState<"provider" | "start" | "stop" | "root" | null>(null);
  const [actionError, setActionError] = useState("");
  const [rootDraft, setRootDraft] = useState<string | null>(null);
  const rootValue = rootDraft ?? root?.model_root_override ?? "";
  const rootChanged = rootValue.trim() !== (root?.model_root_override ?? "");

  async function changeProvider(provider: DecisionState["provider"]) {
    setPending("provider");
    setActionError("");
    try {
      await mutateDecision(() => pyFetch<DecisionState>(DECISION_PATH, {
        method: "PUT",
        body: JSON.stringify({ provider }),
      }), { revalidate: false });
      setRootDraft(null);
    } catch (error) {
      setActionError(describeSettingsSaveError(error, "Decision モデルを変更できませんでした。"));
      await mutateDecision();
    } finally {
      setPending(null);
    }
  }

  async function changeRuntime(action: "start" | "stop") {
    setPending(action);
    setActionError("");
    try {
      await mutateDecision(() => pyFetch<DecisionState>(`${DECISION_PATH}/${action}`, { method: "POST" }), { revalidate: false });
    } catch (error) {
      setActionError(describeSettingsSaveError(error, action === "start" ? `${localLabel} を起動できませんでした。` : `${localLabel} を停止できませんでした。`));
      await mutateDecision();
    } finally {
      setPending(null);
    }
  }

  async function saveRoot() {
    setPending("root");
    setActionError("");
    try {
      await mutateRoot(() => pyFetch<LlamaCppModelRootState>(MODEL_ROOT_PATH, {
        method: "PUT",
        body: JSON.stringify({ model_root: rootValue.trim() }),
      }), { revalidate: false });
      setRootDraft(null);
      await mutateDecision();
    } catch (error) {
      setActionError(describeSettingsSaveError(error, "モデル保存先を保存できませんでした。"));
    } finally {
      setPending(null);
    }
  }

  return (
    <section aria-labelledby="decision-model-heading" className="space-y-3 rounded-lg border bg-card p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex items-center gap-1">
          <h3 id="decision-model-heading" className="font-semibold">Decision モデル</h3>
          <HelpPopover label="Decision モデル">
            <p>Liquid AI d1-2B と Torchcast Decision 4B は AoiTalk サーバー上でテキストや JSON を判定し、選択肢、スコア、はい・いいえの質問に回答します。</p>
            <p>この連携では画像・音声・動画、抽出、LoRA は未対応です。Torchcast の公式評価対象は英語です。ブラウザエージェントは専用の Jev 設定を使います。</p>
            <p>モデルを切り替えると以前のローカルモデルは停止します。Torchcast は CUDA GPU を使用します。</p>
          </HelpPopover>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <AppSelect
            aria-label="Decision モデル"
            size="sm"
            value={decision?.provider ?? ""}
            placeholder={readError ? "取得失敗" : "確認中…"}
            disabled={Boolean(pending) || !decision}
            onValueChange={(value) => {
              if ((value === "jev" || value === "d1-2b" || value === "torchcast-decision-4b-v1.3") && value !== decision?.provider) void changeProvider(value);
            }}
          >
            <option value="jev">Jev API</option>
            <option value="d1-2b">Liquid AI d1-2B（ローカル）</option>
            <option value="torchcast-decision-4b-v1.3">Torchcast Decision 4B（ローカル・GPU）</option>
          </AppSelect>
          {pending === "provider" && <span role="status" className="text-xs text-muted-foreground">保存中…</span>}
        </div>
      </div>

      {readError && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-xs text-destructive">{describeSettingsReadError(readError, "Decision モデルの状態")}</p>
          <Button type="button" size="sm" variant="outline" disabled={Boolean(pending) || isValidating} onClick={() => void mutateDecision()}>再取得</Button>
        </div>
      )}
      {actionError && <p role="alert" className="break-words text-xs text-destructive">{actionError}</p>}

      {decision && (localSelected || localActive) && (
        <div className="space-y-3 border-t pt-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge role="status" variant={decision.local_status === "error" ? "destructive" : "secondary"}>
              {localLabel} {STATUS_LABELS[decision.local_status]}
            </Badge>
            {localSelected && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={Boolean(pending) || localActive || Boolean(readError) || !root || Boolean(rootReadError) || rootChanged}
                onClick={() => void changeRuntime("start")}
              >
                {pending === "start" ? "起動を要求中…" : "セットアップして起動"}
              </Button>
            )}
            <Button type="button" size="sm" variant="outline" disabled={Boolean(pending) || !localActive} onClick={() => void changeRuntime("stop")}>
              {pending === "stop" ? "停止中…" : "停止"}
            </Button>
          </div>
          {decision.local_error && (
            <p role="alert" className="break-words text-xs text-destructive">
              {RUNTIME_ERRORS[decision.local_error] ?? `${localLabel} の処理中にエラーが発生しました。`} ({decision.local_error})
            </p>
          )}
          {decision.model_path && <p className="text-xs text-muted-foreground">モデル保存場所 <code className="break-all">{decision.model_path}</code></p>}

          {localSelected && (
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-1">
                <Label htmlFor="decision-model-root" className="text-xs">モデル保存先</Label>
                <HelpPopover label="モデル保存先">
                  <p>ローカルモデルの共通保存先です。空欄を保存すると設定値を解除します。環境変数で指定された保存先が優先されます。</p>
                </HelpPopover>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  id="decision-model-root"
                  className="min-w-0 flex-1 text-xs"
                  value={rootValue}
                  disabled={Boolean(pending) || localActive || rootLoading}
                  onChange={(event) => setRootDraft(event.target.value)}
                />
                <Button type="button" size="sm" variant="outline" disabled={Boolean(pending) || localActive || rootLoading || (!rootChanged && !rootReadError)} onClick={() => void saveRoot()}>
                  {pending === "root" ? "保存中…" : "保存先を保存"}
                </Button>
              </div>
              {root && (
                <p className="text-xs text-muted-foreground">
                  有効な保存先 <code className="break-all">{root.model_root}</code>{root.model_root_source === "environment" ? "（環境変数）" : ""}
                </p>
              )}
              {rootReadError && <p role="alert" className="text-xs text-destructive">{describeSettingsReadError(rootReadError, "有効なモデル保存先")}</p>}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
