/**
 * Names of the reasoning-effort values as shown in the app. The effort levels keep the names the providers and the
 * CLIs use (low / medium / high / xhigh / max …), so what the screen shows is what a config file or an API call says.
 * Unknown values are shown as they are.
 */
export const EFFORT_LABELS: Record<string, string> = {
  none: "none",
  minimal: "minimal",
  low: "low",
  medium: "medium",
  high: "high",
  xhigh: "xhigh",
  max: "max",
  ultra: "ultra",
  // Response modes some providers use instead of an effort level (Gemini / OpenRouter / Antigravity / Grok).
  fast: "Fast",
  thinking: "Thinking",
  always: "Always",
};

/** True for a value this table names; any other value keeps the label the server gives it. */
export const isNamedEffort = (value: string): boolean => Object.hasOwn(EFFORT_LABELS, value);

export function effortLabel(value: string): string {
  return EFFORT_LABELS[value] ?? value;
}
