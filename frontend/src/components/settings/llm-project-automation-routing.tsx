"use client";

import { type Dispatch, type SetStateAction } from "react";

import { AppSelect } from "@/components/ui/app-select";
import { modelsUsableFor } from "@/lib/model-purpose";
import { pickerGroups, providerPickerModels, unsavableReason } from "@/lib/model-picker";
import { effortLabel } from "@/lib/effort-labels";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { TabsContent } from "@/components/ui/tabs";
import { HelpPopover } from "@/components/ui/help-popover";
import {
  defaultModeForOptions,
  providerSelection,
  reasoningEffortOptionsForModel,
  type LlmProviderCatalog,
  type ModelClassDraft,
} from "./llm-model-section-types";

type LlmProjectAutomationRoutingProps = {
  draft: ModelClassDraft;
  setDraft: Dispatch<SetStateAction<ModelClassDraft>>;
  providers: LlmProviderCatalog[];
  saving: boolean;
  onSave: () => void | Promise<void>;
};

export function LlmProjectAutomationRouting({
  draft,
  setDraft,
  providers,
  saving,
  onSave,
}: LlmProjectAutomationRoutingProps) {
  const inherit = draft.inherit ?? true;
  const selectedProvider = providers.find((item) => item.id === draft.provider);
  // 一覧を読み込めていないとき（providers が空）は、区分も出さず保存もさせない。
  const saveBlocker = unsavableReason(draft, providers.length > 0);
  const { permissions: providerPermissions } = useProviderBilling();
  const billingContext = useFreeTeamBillingContext();
  const selectedModelId = draft.customModel.trim() || draft.model;
  const effortOptions = reasoningEffortOptionsForModel(
    selectedProvider,
    selectedModelId,
  );

  const selectProvider = (providerId: string) => {
    if (!providerId) {
      setDraft((current) => ({
        ...current,
        provider: "",
        model: "",
        customModel: "",
        mode: "",
        baseUrl: "",
        apiKey: "",
      }));
      return;
    }

    const provider = providers.find((item) => item.id === providerId);
    const selection = providerSelection(provider);
    const modelId = selection.customModel.trim() || selection.model;
    const nextEffortOptions = reasoningEffortOptionsForModel(provider, modelId);

    setDraft((current) => ({
      ...current,
      inherit: false,
      provider: providerId,
      ...selection,
      mode: nextEffortOptions.length
        ? defaultModeForOptions(nextEffortOptions, current.mode || "medium")
        : "",
      baseUrl: "",
      apiKey: "",
    }));
  };

  const selectModel = (modelId: string) => {
    const nextEffortOptions = reasoningEffortOptionsForModel(
      selectedProvider,
      modelId,
    );
    setDraft((current) => ({
      ...current,
      model: modelId,
      customModel: "",
      mode: nextEffortOptions.length
        ? defaultModeForOptions(nextEffortOptions, current.mode || "medium")
        : "",
    }));
  };

  return (
    <TabsContent
      value="project_automation"
      className="mt-3 space-y-3"
      data-testid="project-automation-routing-panel"
    >
      <div className="inline-flex items-center gap-1 text-xs">
        <span>Project 自動化</span>
        <HelpPopover label="Project 自動化">Project の概要づくりや進み具合の確認など、Project の自動処理に使うモデルです。既定では会話と同じモデルを使います。</HelpPopover>
      </div>

      <div className="max-w-xs space-y-1">
        <Label className="text-xs">使うモデル</Label>
        <AppSelect
          aria-label="Project 自動化に使うモデル"
          value={inherit ? "inherit" : "dedicated"}
          onChange={(event) => {
            if (event.target.value === "inherit") {
              setDraft((current) => ({ ...current, inherit: true }));
              return;
            }

            if (draft.provider || providers.length === 0) {
              setDraft((current) => ({ ...current, inherit: false }));
              return;
            }

            selectProvider(providers[0].id);
          }}
          disabled={saving}
          className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none dark:bg-input/30"
        >
          <option value="inherit">会話と同じモデル</option>
          <option value="dedicated">専用のモデル</option>
        </AppSelect>
      </div>

      <div className="grid min-w-0 grid-cols-1 gap-3 md:grid-cols-2">
        <div className="min-w-0 space-y-1">
          <Label className="text-xs">プロバイダー</Label>
          <AppSelect
            aria-label="Project 自動化のプロバイダー"
            value={draft.provider}
            onChange={(event) => selectProvider(event.target.value)}
            disabled={saving || inherit}
            className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none dark:bg-input/30"
          >
            <option value="">プロバイダーを選択</option>
            {providers.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </AppSelect>
        </div>

        <div className="min-w-0 space-y-1">
          <Label className="text-xs">モデル</Label>
          <SearchableSelect
            aria-label="Project 自動化のモデル"
            value={draft.customModel.trim() || draft.model}
            onValueChange={selectModel}
            disabled={saving || inherit || !selectedProvider}
            className="w-full"
            groups={selectedProvider ? pickerGroups(providerPickerModels(selectedProvider, modelsUsableFor(selectedProvider.models, "project_automation"), { permissions: providerPermissions, context: billingContext })) : []}
          />
        </div>
      </div>

      {!inherit && (
        <>

          <div className="grid min-w-0 grid-cols-1 gap-3 md:grid-cols-2">
            <div className="min-w-0 space-y-1">
              <Label className="text-xs">接続先 URL（任意）</Label>
              <Input
                aria-label="Project 自動化の接続先 URL"
                value={draft.baseUrl}
                onChange={(event) =>
                  setDraft((current) => ({
                    ...current,
                    baseUrl: event.target.value,
                  }))
                }
                disabled={saving}
                className="h-8"
              />
            </div>
            <div className="min-w-0 space-y-1">
              <Label className="text-xs">APIキー（任意）</Label>
              <Input
                aria-label="Project 自動化の API キー"
                type="password"
                value={draft.apiKey}
                onChange={(event) =>
                  setDraft((current) => ({
                    ...current,
                    apiKey: event.target.value,
                  }))
                }
                placeholder="空欄なら既存値を変更しない"
                disabled={saving}
                className="h-8"
              />
            </div>
          </div>

          {effortOptions.length > 0 && (
            <div className="max-w-xs space-y-1">
              <Label className="text-xs">推論の強さ</Label>
              <AppSelect
                aria-label="Project 自動化の推論の強さ"
                value={draft.mode || defaultModeForOptions(effortOptions)}
                onChange={(event) =>
                  setDraft((current) => ({
                    ...current,
                    mode: event.target.value,
                  }))
                }
                disabled={saving}
                className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none dark:bg-input/30"
              >
                {effortOptions.map((item) => (
                  <option key={item} value={item}>
                    {effortLabel(item)}
                  </option>
                ))}
              </AppSelect>
            </div>
          )}
        </>
      )}

      <div>
        <Button size="sm" onClick={() => void onSave()} disabled={saving || saveBlocker !== null}>
          {saving ? "保存中..." : "Project 自動化の設定を保存"}
        </Button>
        {saveBlocker && <p className="mt-1 text-xs text-muted-foreground" role="status">{saveBlocker}</p>}
      </div>
    </TabsContent>
  );
}
