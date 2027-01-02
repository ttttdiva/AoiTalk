"use client";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { cn } from "@/lib/utils";
import { SettingGroupLabel, SettingRow, SettingsSectionHeader } from "./aoidots-settings-parts";
import { getAoiDotsContextSettings, patchAoiDotsContextSettings, type AoiDotsContextSettings, type AoiDotsContextSettingsResponse } from "@/lib/aoidots-api";

type NumericKey = "max_output_tokens" | "context_window_tokens" | "compaction_percent" | "retain_history_tokens" | "cache_min_prefix_tokens";
const fields: { key: NumericKey; label: string; help: string; min: number; max?: number }[] = [
  { key: "max_output_tokens", label: "出力上限（トークン）", help: "各推論の出力上限。自動では追加上限を設けません。", min: 1 },
  { key: "context_window_tokens", label: "コンテキスト窓（トークン）", help: "各推論のコンテキスト窓。自動ではモデルや実行環境から解決します。", min: 1024, max: 1050000 },
  { key: "compaction_percent", label: "圧縮開始（%）", help: "コンテキスト窓に対する圧縮開始の割合。自動は 80%。", min: 1, max: 100 },
  { key: "retain_history_tokens", label: "保持する履歴（トークン）", help: "圧縮時に保持する履歴の目安。自動はコンテキスト窓の 16%。", min: 1 },
  { key: "cache_min_prefix_tokens", label: "キャッシュ対象の最小長（トークン）", help: "対応する経路のキャッシュ判定に使う入力の最小長。自動は 1024。", min: 1 },
];
type Draft = Record<NumericKey, string> & Pick<AoiDotsContextSettings, "cache_reuse" | "cache_retention">;
function draftFrom(settings: AoiDotsContextSettings): Draft {
  return { cache_reuse: settings.cache_reuse, cache_retention: settings.cache_retention, ...Object.fromEntries(fields.map(({ key }) => [key, settings[key] == null ? "" : String(settings[key])])) } as Draft;
}
export function AoiDotsContextSettings() {
  const [data, setData] = useState<AoiDotsContextSettingsResponse | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setBusy(true); setError("");
    try { const result = await getAoiDotsContextSettings(); setData(result); setDraft(draftFrom(result.settings)); }
    catch (e) { setError(e instanceof Error ? e.message : "設定を取得できませんでした"); }
    finally { setBusy(false); }
  }, []);
  useEffect(() => { const timer = window.setTimeout(() => void load(), 0); return () => window.clearTimeout(timer); }, [load]);
  async function save() {
    if (!draft) return;
    const values = {} as Record<NumericKey, number | null>;
    for (const field of fields) {
      const raw = draft[field.key].trim();
      if (!raw) { values[field.key] = null; continue; }
      const value = Number(raw);
      if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < field.min || (field.max != null && value > field.max)) {
        setError(`${field.label}は ${field.min}${field.max ? `〜${field.max}` : " 以上"}の整数を入力してください。`); return;
      }
      values[field.key] = value;
    }
    setBusy(true); setError(""); setNotice("");
    try { const result = await patchAoiDotsContextSettings({ ...values, cache_reuse: draft.cache_reuse, cache_retention: draft.cache_retention }); setData(result); setDraft(draftFrom(result.settings)); setNotice("保存しました"); }
    catch (e) { setError(e instanceof Error ? e.message : "保存できませんでした"); }
    finally { setBusy(false); }
  }
  const saved = data ? draftFrom(data.settings) : null;
  const changed = (key: keyof Draft) => Boolean(draft && saved && draft[key] !== saved[key]);
  const dirtyKeys = draft && saved ? (Object.keys(draft) as (keyof Draft)[]).filter(changed) : [];
  const labelOf = (key: keyof Draft) => fields.find(field => field.key === key)?.label.replace(/（.*）$/, "") ?? (key === "cache_reuse" ? "キャッシュ再利用" : "キャッシュ保持期間");
  const editable = Boolean(data?.can_update);
  const showBar = editable && dirtyKeys.length > 0;
  const numberRow = (key: NumericKey) => {
    const field = fields.find(item => item.key === key)!;
    const fallback = data?.defaults[key];
    return <SettingRow key={key} label={field.label} htmlFor={`context-${key}`} help={field.help}>
      <Input id={`context-${key}`} type="number" inputMode="numeric" min={field.min} max={field.max} step={1}
        placeholder={fallback == null ? "自動" : `自動（${fallback}）`} value={draft?.[key] ?? ""}
        onChange={event => { if (draft) setDraft({ ...draft, [key]: event.target.value }); setNotice(""); }}
        className={cn("h-8 w-36 text-right tabular-nums", changed(key) && "border-primary")} />
    </SettingRow>;
  };
  return <section className="max-w-3xl text-sm" aria-labelledby="aoidots-context-settings-heading">
    <SettingsSectionHeader id="aoidots-context-settings-heading" title="コンテキスト"
      help={<><p>空欄は自動で、各経路のモデルや実行環境に応じて解決されます。</p><p>制御モデルの設定は同じ設定内の「制御モデル」にあります。</p></>}
      status={data ? <><span>保存ボタンで反映</span>{notice && !showBar ? <><span aria-hidden="true">·</span><span role="status">{notice}</span></> : null}</> : null}
      actions={data && draft ? <Button type="button" size="sm" variant="ghost" disabled={busy || !editable} onClick={() => { setDraft(draftFrom(data.defaults)); setNotice("初期値を入力しました。保存すると反映されます。"); }}>初期値に戻す</Button> : null} />
    {error && !showBar && <div role="alert" className="pb-2 text-destructive">{error} {!data && <button type="button" className="underline" onClick={() => void load()}>再取得</button>}</div>}
    {!data || !draft ? <p className="text-muted-foreground">{busy ? "読み込み中…" : "設定を取得できません"}</p> : <div className="max-w-3xl">
      {!editable && <p className="pb-2 text-xs text-muted-foreground">変更には管理者権限が必要です（読み取り専用）。</p>}
      <fieldset disabled={busy || !editable} className="disabled:opacity-70">
        <SettingGroupLabel>上限</SettingGroupLabel>
        <div className="divide-y divide-border-subtle border-y border-border-subtle">{numberRow("max_output_tokens")}</div>
        <SettingGroupLabel>窓と圧縮</SettingGroupLabel>
        <div className="divide-y divide-border-subtle border-y border-border-subtle">{(["context_window_tokens", "compaction_percent", "retain_history_tokens"] as const).map(numberRow)}</div>
        <SettingGroupLabel>キャッシュ</SettingGroupLabel>
        <div className="divide-y divide-border-subtle border-y border-border-subtle">
          {numberRow("cache_min_prefix_tokens")}
          <SettingRow label="キャッシュ再利用" htmlFor="context-cache-reuse" help="OpenAI公式 Responses は指示と送信ツールを含む推定長で判定し、しきい値未満では自動／オフとも明示ヒントを送りません。プロバイダーの自動処理は続きます。管理対象 llama.cpp はサーバー自動処理で、自動は cache_prompt を有効にします。他のローカル実行環境や CLI では制御されません。">
            <AppSelect id="context-cache-reuse" value={draft.cache_reuse} onChange={event => { setDraft({ ...draft, cache_reuse: event.target.value as Draft["cache_reuse"] }); setNotice(""); }} className={cn("w-36", changed("cache_reuse") && "border-primary")}><option value="auto">自動</option><option value="off">オフ</option></AppSelect>
          </SettingRow>
          <SettingRow label="キャッシュ保持期間" htmlFor="context-cache-retention" help="OpenAI公式 Responses の GPT-5.6 以降では短い＝30分、長い＝12時間です。書き込み料金に影響する場合があり、許可済みの有料経路でのみ使われます。以前のモデルは既定の保持期間です。他のローカル実行環境や CLI では制御されません。">
            <AppSelect id="context-cache-retention" value={draft.cache_retention} onChange={event => { setDraft({ ...draft, cache_retention: event.target.value as Draft["cache_retention"] }); setNotice(""); }} className={cn("w-36", changed("cache_retention") && "border-primary")}><option value="auto">自動</option><option value="short">短い</option><option value="long">長い</option></AppSelect>
          </SettingRow>
        </div>
      </fieldset>
      {showBar && <div data-testid="aoidots-context-save-bar" className="sticky bottom-0 z-10 mt-3 flex flex-wrap items-center gap-2 border-t border-border bg-background/95 py-2.5 backdrop-blur supports-[backdrop-filter]:bg-background/80">
        <span className="text-xs font-medium text-warning">未保存の変更 {dirtyKeys.length} 件</span>
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground" title={dirtyKeys.map(labelOf).join("・")}>{notice || dirtyKeys.map(labelOf).join("・")}</span>
        {error && <span role="alert" className="basis-full text-xs text-destructive sm:order-last">{error}</span>}
        <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => { setDraft(saved); setError(""); setNotice(""); }}>破棄</Button>
        <Button type="button" size="sm" disabled={busy} onClick={() => void save()}>{busy ? "保存中…" : "保存"}</Button>
      </div>}
    </div>}
  </section>;
}
