/**
 * Token usage of one reply, from whichever record its route kept.
 *
 * Local engines store `generation_metrics` (decode speed measured by the
 * server). API and CLI routes store the provider's own `cache_usage`: input,
 * output and reasoning tokens, plus timing when the reply was streamed.
 */
export interface ReplyUsage {
  input?: number;
  output?: number;
  reasoning?: number;
  /** True when reasoning is already counted inside output (OpenAI style);
   * false when it is a separate count (Gemini thoughts). Unknown routes
   * leave it undefined and the label stays neutral. */
  reasoningIncluded?: boolean;
  /** Tokens per second of the visible text, after the first token arrived. */
  rate?: number;
}

type Metrics = {
  tokens_per_second?: number;
  output_tokens?: number;
  prompt_tokens?: number;
};

type ProviderUsage = {
  input_tokens?: number;
  output_tokens?: number;
  reasoning_tokens?: number;
  output_includes_reasoning?: boolean | number;
  cache_provider?: string;
  duration_ms?: number;
  ttft_ms?: number;
};

function positive(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined;
}

export function replyUsage(metadata: { generation_metrics?: Metrics; cache_usage?: ProviderUsage } | undefined) {
  const local = metadata?.generation_metrics;
  const provider = metadata?.cache_usage;
  const usage: ReplyUsage = {};
  const input = positive(local?.prompt_tokens) ?? positive(provider?.input_tokens);
  const output = positive(local?.output_tokens) ?? positive(provider?.output_tokens);
  const reasoning = positive(provider?.reasoning_tokens);
  if (input) usage.input = input;
  if (output) usage.output = output;
  if (reasoning) usage.reasoning = reasoning;
  const flag = provider?.output_includes_reasoning;
  if (flag === true || flag === 1) usage.reasoningIncluded = true;
  else if (flag === false || flag === 0 || provider?.cache_provider === 'gemini') usage.reasoningIncluded = false;
  let rate = positive(local?.tokens_per_second);
  if (!rate && output && provider) {
    // Reasoning tokens arrive before the first visible token, so the speed
    // counts only the visible text over the time after that first token.
    const streaming = (positive(provider.duration_ms) ?? 0) - (positive(provider.ttft_ms) ?? Infinity);
    const visible = output - (usage.reasoningIncluded === false ? 0 : reasoning ?? 0);
    if (streaming > 0 && visible > 0) rate = visible / (streaming / 1000);
  }
  if (rate) usage.rate = rate;
  return usage;
}

export function tokenCount(value: number) {
  if (value >= 100_000) return Math.round(value / 1000) + 'k';
  if (value >= 10_000) return (value / 1000).toFixed(1) + 'k';
  return value.toLocaleString('en-US');
}
