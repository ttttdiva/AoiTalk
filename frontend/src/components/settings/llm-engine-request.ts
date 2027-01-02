import { defaultModeForOptions, reasoningEffortOptionsForModel, type LlmModelCatalogResponse, type LlmProviderCatalog } from "./llm-model-section-types";
import type { LlmModelCatalogResponse as ChatCatalog } from "@/lib/chat-api";

export function settingsReasoningEffortOptions(
  provider: LlmProviderCatalog | null | undefined,
  modelId: string,
): string[] {
  // The generic local-model endpoint still uses its fast/thinking response
  // mode.  Only profile metadata (model or provider settings) opts a local
  // model into the managed Qwen3.8 effort selector and save payload.
  if (provider?.id === "openai_compatible_local") {
    const model = provider.models.find((item) => item.id === modelId);
    const modelHasProfileContract = Boolean(
      model?.reasoning_effort_default && model?.reasoning_effort_wire,
    );
    if (modelHasProfileContract && model?.reasoning_effort_options?.length) {
      return model.reasoning_effort_options;
    }
    const settings = provider.settings;
    const settingsHaveProfileContract = Boolean(
      settings?.reasoning_effort_default && settings?.reasoning_effort_wire,
    );
    return settingsHaveProfileContract ? settings?.reasoning_effort_options ?? [] : [];
  }
  return reasoningEffortOptionsForModel(provider, modelId);
}


/** Build the complete engine change using the same provider/model effort contract as settings. */
export function engineRequestFor(catalog: LlmModelCatalogResponse | ChatCatalog | null, provider: string, model: string): { provider: string; model: string; settings?: { base_url?: string; reasoning_effort?: string } } {
  const selected = catalog?.providers.find(item => item.id === provider) as LlmProviderCatalog | undefined;
  const option = selected?.models.find(item => item.id === model);
  const options = settingsReasoningEffortOptions(selected, model);
  const preferred = option?.reasoning_effort_default ?? selected?.settings?.reasoning_effort_default ?? selected?.settings?.reasoning_effort;
  const settings = {
    ...(option?.base_url ? { base_url: option.base_url } : {}),
    ...(options.length ? { reasoning_effort: defaultModeForOptions(options, preferred || undefined) } : {}),
  };
  return { provider, model, ...(Object.keys(settings).length ? { settings } : {}) };
}
