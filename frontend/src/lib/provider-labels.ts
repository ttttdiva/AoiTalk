/**
 * Display names of the providers the app knows, for places that must name a provider even when the model catalog
 * (GET /llm/models, whose `providers[].label` is the source of truth) could not be read. The names follow the
 * backend catalog (src/services/llm_model_catalog.py LLM_PROVIDER_LABELS) and the エージェント編成 executor names.
 */
export const PROVIDER_LABELS: Record<string, string> = {
  openai: "OpenAI API",
  openrouter: "OpenRouter",
  gemini: "Gemini API",
  deepseek: "DeepSeek API",
  deepinfra: "DeepInfra",
  kimi: "Kimi API",
  hiapi: "HiAPI",
  "codex-cli": "Codex CLI",
  "claude-cli": "Claude Code",
  "claude-code": "Claude Code",
  "antigravity-cli": "Antigravity CLI",
  "grok-cli": "Grok Build CLI",
  "grok-bot": "Grok Bot",
  "muse-remote": "Muse",
  "gpt-dots": "GPT dots",
  "chatgpt-web": "Web ChatGPT",
  ollama: "Ollama",
  sglang: "SGLang",
  openai_compatible_local: "ローカルLLM",
  "llama-cpp": "llama.cpp",
  llama_cpp: "llama.cpp",
  lmstudio: "LM Studio",
  mage_vl: "Mage-VL",
  "routing-profile": "Free Team",
};

type CatalogLike = { id: string; label?: string | null }[] | Map<string, { label?: string | null }> | null | undefined;

/** A provider's display name: the catalog's label first, then PROVIDER_LABELS, then the id itself. */
export function providerLabel(id: string | null | undefined, catalog?: CatalogLike): string {
  const key = String(id ?? "").trim();
  if (!key) return "";
  const fromCatalog = catalog instanceof Map ? catalog.get(key)?.label : catalog?.find(item => item.id === key)?.label;
  return fromCatalog?.trim() || PROVIDER_LABELS[key] || PROVIDER_LABELS[key.toLowerCase()] || key;
}

/** Title for a model shown by its id because no display name could be read. */
export const MODEL_ID_ONLY_TITLE = "モデルの表示名を読み込めませんでした";
