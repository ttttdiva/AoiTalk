"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { Calendar, Loader2, Link2, Unplug } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { SettingsInlineNotice, describeSettingsSaveError } from "@/components/settings/settings-connection";
import { SettingsDisclosure } from "@/components/settings/settings-disclosure";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import {
  disconnectGoogleCalendar,
  getGoogleCalendarSettings,
  startGoogleCalendarConnect,
  updateGoogleCalendarSettings,
  type GoogleCalendarSettings,
} from "@/lib/google-calendar-integration";

export function GoogleCalendarSection() {
  const [expanded, setExpanded] = useState(false);
  // Google Calendar設定（サーバー状態）は SWR で管理。取得タイミングは従来どおり
  // 呼び出し側（トグル/接続コールバック）で駆動するため自動 revalidation は無効化する。
  // 取得失敗時は従来同様に直前値を保持する。
  const settingsRef = useRef<GoogleCalendarSettings | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const { data: settings = null, mutate: mutateGcal } = useSWR<GoogleCalendarSettings | null>(
    "settings/google-calendar",
    async () => {
      try {
        const loaded = await getGoogleCalendarSettings();
        setLoadFailed(false);
        return loaded;
      } catch (error) {
        setLoadFailed(true);
        toast.error(describeSettingsSaveError(error, "Google Calendar の設定を取得できませんでした。"));
        return settingsRef.current;
      }
    },
    {
      revalidateOnMount: false,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      keepPreviousData: true,
      dedupingInterval: 0,
    },
  );
  settingsRef.current = settings;
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [reminderMinutes, setReminderMinutes] = useState("10");

  const loadSettings = useCallback(async () => {
    setLoading(true);
    try {
      await mutateGcal();
    } finally {
      setLoading(false);
    }
  }, [mutateGcal]);

  useEffect(() => {
    if (expanded && !settings) void loadSettings();
  }, [expanded, loadSettings, settings]);

  useEffect(() => {
    if (!settings) return;
    setReminderMinutes(String(settings.default_event_reminder_minutes ?? 10));
  }, [settings]);

  useEffect(() => {
    const handler = (event: MessageEvent) => {
      const data = event.data as
        | { source?: string; success?: boolean; error?: string }
        | undefined;
      if (data?.source !== "aoitalk-google-calendar") return;
      setConnecting(false);
      if (data.success) {
        toast.success("Google Calendar に接続しました");
        void loadSettings();
      } else {
        toast.error(describeSettingsSaveError(data.error ? new Error(data.error) : null, "Google Calendar に接続できませんでした。"));
      }
    };
    window.addEventListener("message", handler);
    return () => window.removeEventListener("message", handler);
  }, [loadSettings]);

  const handleConnect = useCallback(async () => {
    setConnecting(true);
    try {
      const url = await startGoogleCalendarConnect();
      const popup = window.open(
        url,
        "aoitalk-google-calendar",
        "width=520,height=720,noopener,noreferrer",
      );
      if (!popup) {
        window.location.href = url;
        return;
      }
    } catch (error) {
      setConnecting(false);
      toast.error(describeSettingsSaveError(error, "Google Calendar に接続できませんでした。"));
    }
  }, []);

  const handleDisconnect = useCallback(async () => {
    setDisconnecting(true);
    try {
      await mutateGcal(await disconnectGoogleCalendar(), { revalidate: false });
      toast.success("Google Calendar の接続を解除しました");
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "接続を解除できませんでした。"));
    } finally {
      setDisconnecting(false);
    }
  }, [mutateGcal]);

  const handleActionChange = useCallback(
    async (value: "open_template" | "create_event" | null) => {
      if (value !== "open_template" && value !== "create_event") return;
      setSaving(true);
      try {
        await mutateGcal(
          await updateGoogleCalendarSettings({ default_action: value }),
          { revalidate: false },
        );
        toast.success("Google Calendar の設定を保存しました");
      } catch (error) {
        toast.error(describeSettingsSaveError(error, "設定を保存できませんでした。"));
      } finally {
        setSaving(false);
      }
    },
    [mutateGcal],
  );

  const handleReminderMinutesSave = useCallback(async () => {
    const minutes = Number(reminderMinutes);
    if (!Number.isFinite(minutes) || minutes < 0) return;
    setSaving(true);
    try {
      await mutateGcal(
        await updateGoogleCalendarSettings({
          default_event_reminder_minutes: Math.floor(minutes),
        }),
        { revalidate: false },
      );
      toast.success("Google Calendar の設定を保存しました");
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "設定を保存できませんでした。"));
    } finally {
      setSaving(false);
    }
  }, [reminderMinutes, mutateGcal]);

  return (
    <SettingsDisclosure
      id="google-calendar"
      targetId="google-calendar"
      title="Google Calendar"
      icon={<Calendar className="size-4" />}
      summary={
        settings ? (
          <Badge variant="secondary">{settings.connected ? "接続済み" : "未接続"}</Badge>
        ) : null
      }
      open={expanded}
      onOpenChange={setExpanded}
    >
        {loading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-3 animate-spin" />
            読み込み中...
          </div>
        ) : settings ? (
          <>
            <div className="space-y-1 text-sm">
              <p>
                状態:{" "}
                <span className="font-medium">
                  {settings.connected ? "接続済み" : "未接続"}
                </span>
              </p>
              {settings.email ? <p>アカウント: {settings.email}</p> : null}
              {!settings.configured ? (
                <p className="text-xs text-muted-foreground">
                  サーバーに Google Calendar の OAuth 設定がありません。
                </p>
              ) : null}
            </div>

            <div className="space-y-2">
              <div className="inline-flex items-center gap-1">
                <Label className="text-xs">Google Calendar への既定の動作</Label>
                <HelpPopover label="Google Calendar への既定の動作">「直接作成して自動同期」では、開始日時のあるタスクも自動で Google Calendar に同期されます。</HelpPopover>
              </div>
              <Select
                value={settings.default_action}
                onValueChange={handleActionChange}
              >
                <SelectTrigger className="w-full">
                  <span>
                    {settings.default_action === "create_event"
                      ? "直接作成して自動同期"
                      : "Google の作成画面を開く"}
                  </span>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="open_template">
                    Google の作成画面を開く
                  </SelectItem>
                  <SelectItem value="create_event">
                    直接作成して自動同期
                  </SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-2">
              <div className="inline-flex items-center gap-1">
                <Label
                  htmlFor="google-calendar-reminder-minutes"
                  className="text-xs"
                >
                  Google の予定の通知（何分前）
                </Label>
                <HelpPopover label="Google の予定の通知（何分前）">Google Calendar に直接作成した予定の通知に使います。AoiTalk のタスクごとの通知は、各タスクで設定します。</HelpPopover>
              </div>
              <div className="flex items-center gap-2">
                <Input
                  id="google-calendar-reminder-minutes"
                  type="number"
                  min={0}
                  step={1}
                  value={reminderMinutes}
                  onChange={(event) => setReminderMinutes(event.target.value)}
                  className="h-8 w-28"
                />
                <Button
                  type="button"
                  size="sm"
                  onClick={handleReminderMinutesSave}
                  disabled={
                    saving ||
                    !Number.isFinite(Number(reminderMinutes)) ||
                    Number(reminderMinutes) < 0
                  }
                >
                  保存
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant={settings.connected ? "secondary" : "default"}
                onClick={handleConnect}
                disabled={connecting || !settings.configured}
              >
                {connecting ? (
                  <Loader2 className="mr-1 size-3 animate-spin" />
                ) : (
                  <Link2 className="mr-1 size-3" />
                )}
                {settings.connected ? "再接続" : "Google に接続"}
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={handleDisconnect}
                disabled={disconnecting || !settings.connected}
              >
                {disconnecting ? (
                  <Loader2 className="mr-1 size-3 animate-spin" />
                ) : (
                  <Unplug className="mr-1 size-3" />
                )}
                接続解除
              </Button>
            </div>
            {saving ? (
              <p className="text-xs text-muted-foreground">保存中...</p>
            ) : null}
          </>
        ) : loadFailed ? (
          <SettingsInlineNotice
            tone="error"
            action={{ label: "再読み込み", onClick: () => void loadSettings() }}
          >
            Google Calendar の設定を取得できませんでした。
          </SettingsInlineNotice>
        ) : null}
    </SettingsDisclosure>
  );
}
