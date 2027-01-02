import type { Resource, ResourceHistory } from "./resources-api";
export const resourceStates: Record<Resource["state"], string> = { free: "空き", in_use: "使用中", full: "満杯", stale: "止まっている疑い", offline: "接続なし" };
export const resourceKinds: Record<Resource["kind"], string> = { device: "スマホ実機", gpu: "GPU", cpu: "CPU（重い処理）", gpt_dots_vm: "GPT dots の VM", muse_vm: "Muse の VM", grok_bot_vm: "Grok Bot",
  desktop: "デスクトップ", browser: "ブラウザ", ram: "RAM", pickle_vm: "Pickle VM", cue_vm: "Cue VM", claude_duet_vm: "Claude Duet VM",
};
export const resourceReasons = { held: "使用中", vram_short: "VRAM 不足", slots_full: "演算の枠が満杯", offline: "接続されていない", signin_required: "サインイン切れ" } as const;
export const resourceEnds: Record<ResourceHistory["end"] | "in_use" | "confirming", string> = { released: "返却", auto_released_stale: "自動返却（応答なし）", force_released: "強制返却", expired: "上限で返却", in_use: "使用中", confirming: "返却の確認中" };
export const duration = (seconds: number) => { const n = Math.max(0, Math.floor(seconds)); return n < 60 ? `${n} 秒` : n < 3600 ? `${Math.floor(n / 60)} 分` : `${Math.floor(n / 3600)} 時間 ${Math.floor(n % 3600 / 60)} 分`; };
export const elapsed = (date: string) => duration((Date.now() - new Date(date).getTime()) / 1000);
export const time = (date: string) => Number.isNaN(Date.parse(date)) ? "—" : new Date(date).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
export const gb = (mb: number) => `${(mb / 1024).toFixed(1)} GB`;
