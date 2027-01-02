"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { AppSelect } from "@/components/ui/app-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import type { components } from "@/lib/api-types.gen";

type Campaign = components["schemas"]["CampaignStatus"];
type Update = components["schemas"]["CampaignUpdate"];
const endpoint = "/api/python-proxy/llm/hiapi-campaign";
const number = (n: number | null) => n == null ? "取得できません" : n.toLocaleString("ja-JP");
const date = (s: string | null) => {
  if (!s || Number.isNaN(Date.parse(s))) return "取得できません";
  return new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(s));
};
const reasons: Record<string, string> = { header_unconfigured: "ヘッダー未設定のため無効", disabled: "設定が無効です", outside_period: "キャンペーン期間外のため無効", invalid_limits: "利用上限を確認できないため無効", key_unconfigured: "APIキー未設定のため無効", accounting_unavailable: "会計が利用できないため無効", quota_exhausted: "無料枠の上限に達したため無効" };
type Effort = "none" | "high" | "max";
const effortOf = (value: string | null | undefined): Effort => value === "high" || value === "max" ? value : "none";
export function HiapiCampaignSettings({ isAdmin = true, summaryOnly = false }: { isAdmin?: boolean; summaryOnly?: boolean }) {
  const [state, setState] = useState<Campaign | null>(null);
  const [draft, setDraft] = useState<Pick<Campaign, "enabled" | "header_name" | "tool_mode"> & { reasoning_effort: Effort } | null>(null);
  const [value, setValue] = useState("");
  const [changed, setChanged] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const busy = useRef(false);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(endpoint, { credentials: "include", cache: "no-store" });
      if (!response.ok) throw new Error();
      const data: Campaign = await response.json();
      if (typeof data?.active !== "boolean") throw new Error();
      setState(data); setDraft({ enabled: data.enabled, header_name: data.header_name, tool_mode: data.tool_mode, reasoning_effort: effortOf(data.reasoning_effort) }); setValue(""); setChanged(false); setError("");
    } catch { setState(null); setDraft(null); setError("キャンペーン状態を取得できませんでした"); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { if (isAdmin) void Promise.resolve().then(load); }, [isAdmin, load]);
  useEffect(() => {
    if (!isAdmin) return;
    const refresh = () => void load();
    window.addEventListener("hiapi-key-saved", refresh);
    return () => window.removeEventListener("hiapi-key-saved", refresh);
  }, [isAdmin, load]);
  const [resetState, setResetState] = useState<"idle" | "working" | "done" | "failed">("idle");
  const resetHealth = async () => {
    if (resetState === "working") return;
    setResetState("working");
    try {
      const response = await fetch("/api/python-proxy/settings/route-health/reset", { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ targets: ["hiapi"] }) });
      if (!response.ok) throw new Error();
      setResetState("done");
    } catch { setResetState("failed"); }
  };
  const dirty = !!state && !!draft && (changed || draft.enabled !== state.enabled || draft.header_name !== state.header_name || draft.tool_mode !== state.tool_mode || draft.reasoning_effort !== effortOf(state.reasoning_effort));
  const save = async () => {
    if (!draft || !dirty || busy.current) return;
    busy.current = true; setSaving(true); setError("");
    try {
      const body: Update = { ...draft, ...(changed ? { header_value: value } : {}) };
      const response = await fetch(endpoint, { method: "PUT", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!response.ok) throw new Error();
      await load();
    } catch { setError("キャンペーン設定を保存できませんでした"); }
    finally { busy.current = false; setSaving(false); }
  };
  if (!isAdmin) return null;
  const unavailable = state && (state.daily_used == null || state.total_used == null);
  return <section className="space-y-3 rounded-md border p-3 text-sm" aria-label="HiAPI キャンペーン">
    <h3 className="font-semibold">HiAPI キャンペーン</h3>
    {error && <p role="alert">{error}</p>}
    {loading && <p>状態を確認中</p>}
    {!loading && !state && <Button type="button" variant="outline" onClick={() => void load()}>再読み込み</Button>}
    {state && <>
      <p role="status">{unavailable ? "会計が利用できないため無効" : state.active ? "無料枠を利用可能" : !state.header_configured ? "ヘッダー未設定のため無効" : reasons[state.reason] ?? "無料枠は無効です"}</p>
      {!summaryOnly && <p>{state.in_period ? "期間内" : "期間外"}（日本時間）</p>}
      <p>期間: {date(state.starts_at)} 〜 {date(state.ends_at)}（日本時間）</p>
      <p>当日 {number(state.daily_used)} / {number(state.daily_limit)} トークン・総量 {number(state.total_used)} / {number(state.total_limit)} トークン</p>
    </>}
    {!summaryOnly && state && draft && <>
      <p>毎日17:00（日本時間）に区切ります。{number(state.rpm)} RPM・同時 {number(state.concurrency)}</p>
      <p>無料の印がないモデル選択は従量課金です。</p>
      {dirty && <p>未保存の変更があります。上の状態は保存済みの設定です。</p>}
      <fieldset disabled={loading || saving} className="space-y-3">
        <label className="flex min-h-10 items-center gap-2"><Checkbox disabled={loading || saving} checked={draft.enabled} onCheckedChange={checked => setDraft({ ...draft, enabled: checked === true })} />利用資格と公式ヘッダーを確認して有効にする</label>
        <div className="grid gap-3 md:grid-cols-2"><div className="space-y-1"><Label htmlFor="hiapi-header-name">ヘッダー名</Label><Input id="hiapi-header-name" value={draft.header_name} onChange={e => setDraft({ ...draft, header_name: e.target.value })} /></div>
        <div className="space-y-1"><Label htmlFor="hiapi-header-value">ヘッダー値</Label><Input id="hiapi-header-value" type="password" autoComplete="new-password" value={value} placeholder={state.header_value_configured ? "設定済み。空なら維持" : "未設定"} onChange={e => { setValue(e.target.value); setChanged(true); }} /></div></div>
        <Button type="button" variant="outline" onClick={() => { setValue(""); setChanged(true); }}>ヘッダー値を解除</Button>
        <div className="max-w-xs space-y-1"><Label htmlFor="hiapi-tool-mode">ツール方式</Label><AppSelect alignItemWithTrigger={false} disabled={loading || saving} id="hiapi-tool-mode" value={draft.tool_mode} onValueChange={v => setDraft({ ...draft, tool_mode: v === "text" ? "text" : "native" })}><option value="native">native</option><option value="text">text</option></AppSelect></div>
        <div className="max-w-xs space-y-1"><Label htmlFor="hiapi-reasoning-effort">思考の強さ</Label><AppSelect alignItemWithTrigger={false} disabled={loading || saving} id="hiapi-reasoning-effort" value={draft.reasoning_effort} onValueChange={v => setDraft({ ...draft, reasoning_effort: v === "high" || v === "max" ? v : "none" })}><option value="none">none（送らない）</option><option value="high">high</option><option value="max">max</option></AppSelect></div>
        <Button type="button" disabled={!dirty || loading || saving} onClick={() => void save()}>キャンペーン設定を保存</Button>
      </fieldset>
      <div className="space-y-1">
        <p>続けて失敗した経路は、しばらくの間うしろに回されます。設定を直したあとは、過去の失敗による罰を今すぐ解除できます（失敗の記録そのものは残ります）。</p>
        <Button type="button" variant="outline" disabled={resetState === "working"} onClick={() => void resetHealth()}>{resetState === "working" ? "解除中…" : "失敗の罰を解除"}</Button>
        {resetState === "done" && <p>HiAPI の罰を解除しました。</p>}
        {resetState === "failed" && <p>解除できませんでした。時間をおいてもう一度試してください。</p>}
      </div>
    </>}
  </section>;
}
