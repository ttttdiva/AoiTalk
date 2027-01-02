"use client";

import { useEffect, useState } from "react";
import { MessagesSquare } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { pyFetch } from "./llm-model-section-types";
import { GptDotsStatus } from "./gpt-dots-status";
import { describeSettingsSaveError } from "./settings-connection";
import { SettingsDisclosure } from "./settings-disclosure";

type DotsSettings = { user_oauth_token_configured?: boolean; target?: string; bot_id?: string; timeout_seconds?: number; prompt_prefix?: string };

export function GptDotsSection() {
  const [settings, setSettings] = useState<DotsSettings>({});
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    let active = true;
    void pyFetch<{ settings: { gpt_dots?: DotsSettings } }>("/settings").then(data => {
      if (!active) return;
      const value = data.settings.gpt_dots ?? {};
      setSettings({ user_oauth_token_configured: value.user_oauth_token_configured, target: value.target ?? "", bot_id: value.bot_id ?? "", timeout_seconds: value.timeout_seconds ?? 3600, prompt_prefix: value.prompt_prefix ?? "" });
    }).catch(() => { if (active) setMessage("設定を読み込めませんでした。"); });
    return () => { active = false; };
  }, []);
  const save = async () => {
    setBusy(true); setMessage("");
    try {
      const entries: [string, string | number][] = [["target", settings.target ?? ""], ["bot_id", settings.bot_id ?? ""], ["timeout_seconds", settings.timeout_seconds ?? 3600], ["prompt_prefix", settings.prompt_prefix ?? ""]];
      for (const [key, value] of entries) await pyFetch("/settings", { method: "PATCH", body: JSON.stringify({ key: `gpt_dots.${key}`, value }) });
      setRevision(value => value + 1); setMessage("設定を保存しました。");
    } catch (error) { setMessage(describeSettingsSaveError(error, "設定を保存できませんでした。")); }
    finally { setBusy(false); }
  };
  const tokenBadge = settings.user_oauth_token_configured === undefined
    ? null
    : <Badge variant="secondary">{settings.user_oauth_token_configured ? "トークン設定済み" : "トークン未設定"}</Badge>;
  return <SettingsDisclosure
    title="GPT dots（Slack DM）"
    icon={<MessagesSquare className="size-4" />}
    id="gpt-dots"
    targetId="gpt-dots"
    summary={tokenBadge}
    help={<><p>Slack App の OAuth &amp; Permissions で User Token Scopes を設定し、User OAuth Token を .env の GPT_DOTS_SLACK_USER_TOKEN に設定してください。</p><p>必須: chat:write、im:history。メンバー ID を使う場合: im:write。添付: files:read、files:write。</p></>}
    contentClassName="text-sm"
  >
    <GptDotsStatus key={revision} />
    <p>トークン: {settings.user_oauth_token_configured ? "設定済み" : "未設定"}</p>
    <label className="block space-y-1">dots のメンバー ID または DM チャンネル ID<Input value={settings.target ?? ""} onChange={event => setSettings({ ...settings, target: event.target.value })} placeholder="U... / D..." /></label>
    <label className="block space-y-1">dots の Bot ID（宛先の形式にかかわらず必須）<Input value={settings.bot_id ?? ""} onChange={event => setSettings({ ...settings, bot_id: event.target.value })} placeholder="B..." /></label>
    <label className="block space-y-1">待ち時間の上限（秒）<Input type="number" min={1} value={settings.timeout_seconds ?? 3600} onChange={event => setSettings({ ...settings, timeout_seconds: Number(event.target.value) })} /></label>
    <label className="block space-y-1">依頼の前置き<textarea className="min-h-24 w-full rounded-md border bg-background p-2" value={settings.prompt_prefix ?? ""} onChange={event => setSettings({ ...settings, prompt_prefix: event.target.value })} /></label>
    <div className="flex gap-2"><Button type="button" size="sm" disabled={busy} onClick={() => void save()}>保存</Button></div>
    <p className="text-xs text-muted-foreground">接続確認は保存済みの設定を使い、メッセージを送信しません。</p>
    {message && <p role="status">{message}</p>}
  </SettingsDisclosure>;
}
