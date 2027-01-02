"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CalendarClock } from "lucide-react";
import { SettingsInlineNotice } from "./settings-connection";
import { SettingsSwitch, SettingsSwitchRow } from "./settings-disclosure";

const KEY = "personal.deadline_chat_draft.enabled";

function readEnabled(value: unknown): boolean {
  if (!value || typeof value !== "object") throw new Error("設定の形式を確認できません");
  const settings = (value as Record<string, unknown>).settings;
  if (!settings || typeof settings !== "object") throw new Error("設定の形式を確認できません");
  const personal = (settings as Record<string, unknown>).personal;
  if (personal === undefined) return false;
  if (!personal || typeof personal !== "object") throw new Error("設定の形式を確認できません");
  const draft = (personal as Record<string, unknown>).deadline_chat_draft;
  if (draft === undefined) return false;
  if (!draft || typeof draft !== "object") throw new Error("設定の形式を確認できません");
  const enabled = (draft as Record<string, unknown>).enabled;
  if (enabled === undefined) return false;
  if (typeof enabled !== "boolean") throw new Error("設定値はJSON booleanではありません");
  return enabled;
}

async function settingsRequest(method: "GET" | "PATCH", value?: boolean): Promise<unknown> {
  const response = await fetch("/api/python-proxy/settings", {
    method,
    credentials: "include",
    cache: "no-store",
    headers: method === "PATCH" ? { "Content-Type": "application/json" } : undefined,
    body: method === "PATCH" ? JSON.stringify({ key: KEY, value, persist: true }) : undefined,
  });
  if (!response.ok) throw new Error(response.status === 403 ? "変更には管理者の権限が必要です" : method === "PATCH" ? "保存できませんでした" : "読み込めませんでした");
  return response.json();
}

export function PersonalDeadlineChatDraftSetting({ isAdmin }: { isAdmin: boolean }) {
  const [enabled, setEnabled] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const epoch = useRef(0);

  const reload = useCallback(async () => {
    const current = ++epoch.current;
    setLoaded(false);
    setMessage("");
    try {
      const next = readEnabled(await settingsRequest("GET"));
      if (epoch.current !== current) return;
      setEnabled(next);
      setLoaded(true);
    } catch {
      if (epoch.current === current) setMessage("読み込めませんでした");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load the server-owned setting after mount.
    void reload();
    return () => { epoch.current += 1; };
  }, [reload]);

  async function toggle() {
    if (!isAdmin || !loaded || busy) return;
    const current = ++epoch.current;
    const next = !enabled;
    setBusy(true);
    setMessage("");
    try {
      await settingsRequest("PATCH", next);
      const confirmed = readEnabled(await settingsRequest("GET"));
      if (epoch.current !== current) return;
      setEnabled(confirmed);
      setMessage(confirmed === next ? "保存しました" : "保存された値を読み直しました。表示を確認してください");
    } catch (error) {
      if (epoch.current === current) {
        setMessage(error instanceof Error && error.message === "変更には管理者の権限が必要です" ? error.message : "保存できませんでした");
        try {
          const confirmed = readEnabled(await settingsRequest("GET"));
          if (epoch.current === current) setEnabled(confirmed);
        } catch {
          if (epoch.current === current) setLoaded(false);
        }
      }
    } finally {
      if (epoch.current === current) setBusy(false);
    }
  }

  const failed = Boolean(message) && !loaded;
  const saved = message === "保存しました";
  return (
    <SettingsSwitchRow
      title="個人Agentの期限候補"
      icon={<CalendarClock className="size-4" />}
      targetId="personal-deadline-chat-draft"
      help="ローカル限定の private Chat で、本人が書いた日付を期限候補として確認用に下書きします。台帳への反映には本人の受理が必要です。既定は OFF です。"
      summary={!isAdmin ? <span className="text-xs text-muted-foreground">管理者のみ変更できます</span> : undefined}
      control={
        <SettingsSwitch
          label="個人Agentの期限候補を有効にする"
          checked={enabled}
          disabled={!isAdmin || !loaded || busy}
          onCheckedChange={() => void toggle()}
        />
      }
    >
      {message ? (
        <SettingsInlineNotice
          tone={saved ? "success" : "neutral"}
          action={failed ? { label: "再読み込み", onClick: () => void reload() } : undefined}
        >
          {message}
        </SettingsInlineNotice>
      ) : null}
    </SettingsSwitchRow>
  );
}
