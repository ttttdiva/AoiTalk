import type { Resource } from "./resources-api";
export const kinds: { kind: Resource["kind"]; label: string }[] = [
  { kind: "device", label: "スマホ実機" },
  { kind: "gpu", label: "GPU" },
  { kind: "cpu", label: "CPU（重い処理）" },
  { kind: "gpt_dots_vm", label: "GPT dots の VM" },
  { kind: "muse_vm", label: "Muse の VM" },
  { kind: "grok_bot_vm", label: "Grok Bot" },
];
/** 測った使用量は小数になる（0.0999…）。表示は小数第 1 位まで。 */
export function formatSlots(value: number): string {
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10);
}
export const states: Record<Resource["state"], string> = {
  free: "● 空き",
  in_use: "● 使用中",
  full: "◐ 満杯",
  stale: "■ 止まっている疑い",
  offline: "○ 接続なし",
};
export const ends = {
  released: "返却",
  auto_released_stale: "自動返却（応答なし）",
  force_released: "強制返却",
  expired: "上限で返却",
  in_use: "使用中",
  confirming: "返却の確認中",
};
export function elapsed(date: string) {
  const seconds = Math.max(
    0,
    Math.floor((Date.now() - Date.parse(date)) / 1000),
  );
  return Number.isFinite(seconds)
    ? `${Math.floor(seconds / 60)}分${seconds % 60}秒`
    : "不明";
}
export function stamp(date: string | null) {
  if (!date) return "—";
  const d = new Date(date);
  return Number.isNaN(d.getTime()) ? "不明" : d.toLocaleString("ja-JP");
}
export function decodeId(value: string | string[] | undefined) {
  const s = Array.isArray(value) ? value[0] : value;
  if (!s) return "";
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}
