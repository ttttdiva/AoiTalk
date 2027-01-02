"use client";

import { useCallback, useRef, useState } from "react";
import { CircleGauge, Loader2, Rocket } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { HelpPopover } from "@/components/ui/help-popover";
import { SettingsDisclosure, SettingsToggleField } from "@/components/settings/settings-disclosure";
import { SettingsInlineNotice, describeSettingsSaveError } from "@/components/settings/settings-connection";

const API_PREFIX = "/api/python-proxy";
export const DRAMA3_SETTINGS_PREFIX = "tts_settings.drama3_tts";
const DEFAULT_BASE_URL = "http://127.0.0.1:18767";

type Drama3RuntimeSettings = {
  base_url: string;
  launcher: string;
  auto_start: boolean;
  timeout: number;
  startup_timeout: number;
};

type SettingsResponse = {
  settings?: {
    tts?: { drama3_tts?: Partial<Drama3RuntimeSettings> };
    tts_settings?: { drama3_tts?: Partial<Drama3RuntimeSettings> };
    drama3_tts?: Partial<Drama3RuntimeSettings>;
  };
};

const DEFAULTS: Drama3RuntimeSettings = {
  base_url: DEFAULT_BASE_URL,
  launcher: "",
  auto_start: false,
  timeout: 900,
  startup_timeout: 30,
};

async function pyFetch<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const error = new Error(await response.text()) as Error & { status?: number };
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

function readDrama3Settings(payload: SettingsResponse): Drama3RuntimeSettings {
  const root = payload.settings || {};
  const value = root.tts?.drama3_tts || root.tts_settings?.drama3_tts || root.drama3_tts || {};
  return {
    ...DEFAULTS,
    ...value,
    base_url: typeof value.base_url === "string" && value.base_url.trim() ? value.base_url : DEFAULT_BASE_URL,
    launcher: typeof value.launcher === "string" ? value.launcher : "",
    auto_start: value.auto_start === true,
    timeout: typeof value.timeout === "number" && Number.isFinite(value.timeout) ? value.timeout : DEFAULTS.timeout,
    startup_timeout: typeof value.startup_timeout === "number" && Number.isFinite(value.startup_timeout) ? value.startup_timeout : DEFAULTS.startup_timeout,
  };
}

export interface Drama3RuntimeSettingsProps {
  /** The settings route is administrator-protected in authenticated deployments. */
  isAdmin?: boolean;
}

export function Drama3RuntimeSettings({ isAdmin = true }: Drama3RuntimeSettingsProps) {
  const [settings, setSettings] = useState<Drama3RuntimeSettings>(DEFAULTS);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const loadedRef = useRef(false);

  const refresh = useCallback(async () => {
    setMessage("");
    try {
      const payload = await pyFetch<SettingsResponse>("/settings");
      setSettings(readDrama3Settings(payload));
      setReady(true);
    } catch (error) {
      setReady(false);
      setMessage(describeSettingsSaveError(error, "Drama3サービス設定の取得に失敗しました"));
    }
  }, []);

  const loadWhenOpened = (open: boolean) => {
    if (!open || loadedRef.current) return;
    loadedRef.current = true;
    setLoading(true);
    void refresh().finally(() => setLoading(false));
  };

  const save = async <K extends keyof Drama3RuntimeSettings>(key: K, value: Drama3RuntimeSettings[K]) => {
    const previous = settings[key];
    setSettings((current) => ({ ...current, [key]: value }));
    setSaving(true);
    setMessage("");
    try {
      await pyFetch("/settings", {
        method: "PATCH",
        body: JSON.stringify({ key: `${DRAMA3_SETTINGS_PREFIX}.${key}`, value, persist: true }),
      });
      setMessage("Drama3サービス設定を保存しました。");
    } catch (error) {
      setSettings((current) => ({ ...current, [key]: previous }));
      setMessage(describeSettingsSaveError(error, "Drama3サービス設定の保存に失敗しました"));
    } finally {
      setSaving(false);
    }
  };

  const checkHealth = async () => {
    setChecking(true);
    setStatus(null);
    try {
      const payload = await pyFetch<{ status?: string }>("/tts/drama3/health");
      setStatus(payload.status ? `接続中（${payload.status}）` : "接続できました");
    } catch (error) {
      setStatus(describeSettingsSaveError(error, "Drama3サービスに接続できません"));
    } finally {
      setChecking(false);
    }
  };

  return (
    <SettingsDisclosure
      title="Drama3-Japaneseサービス"
      id="drama3-runtime"
      targetId="drama3-runtime"
      icon={<Rocket className="size-4" />}
      help="キャラクターの読み上げに使う共有Drama3サービスの接続先と、自動起動するランチャーを設定します。"
      onOpenChange={loadWhenOpened}
      contentClassName="space-y-3"
    >
      {loading && <p className="text-xs text-muted-foreground">Drama3サービス設定を取得中...</p>}
      {!isAdmin && <SettingsInlineNotice>Drama3サービスの起動設定は管理者だけが変更できます。</SettingsInlineNotice>}
      <fieldset disabled={!ready || saving || !isAdmin} className="contents disabled:opacity-60">
        <div className="space-y-1">
          <div className="inline-flex items-center gap-1">
            <Label htmlFor="drama3-base-url">サービスURL</Label>
            <HelpPopover label="Drama3サービスURL">既定は http://127.0.0.1:18767。ブラウザから直接アクセスせず、AoiTalk APIがこのURLへ接続します。</HelpPopover>
          </div>
          <Input id="drama3-base-url" value={settings.base_url} onChange={(event) => setSettings((current) => ({ ...current, base_url: event.target.value }))} onBlur={() => void save("base_url", settings.base_url)} placeholder={DEFAULT_BASE_URL} />
        </div>
        <div className="space-y-1">
          <div className="inline-flex items-center gap-1">
            <Label htmlFor="drama3-launcher">launcher</Label>
            <HelpPopover label="Drama3 launcher">Drama3サービスを起動するlauncherのパスまたはコマンドを指定します。未設定の場合は自動起動しません。</HelpPopover>
          </div>
          <Input id="drama3-launcher" value={settings.launcher} onChange={(event) => setSettings((current) => ({ ...current, launcher: event.target.value }))} onBlur={() => void save("launcher", settings.launcher)} placeholder="（任意）Drama3サービスのlauncher" />
        </div>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="space-y-1 text-xs text-muted-foreground"><span>接続タイムアウト（秒）</span><Input type="number" min="1" max="3600" value={settings.timeout} onChange={(event) => setSettings((current) => ({ ...current, timeout: Number(event.target.value) || DEFAULTS.timeout }))} onBlur={() => void save("timeout", settings.timeout)} /></label>
          <label className="space-y-1 text-xs text-muted-foreground"><span>起動待ち（秒）</span><Input type="number" min="1" max="3600" value={settings.startup_timeout} onChange={(event) => setSettings((current) => ({ ...current, startup_timeout: Number(event.target.value) || DEFAULTS.startup_timeout }))} onBlur={() => void save("startup_timeout", settings.startup_timeout)} /></label>
        </div>
        <SettingsToggleField label="AoiTalk起動時にlauncherを使う" checked={settings.auto_start} disabled={!ready || saving || !isAdmin} onCheckedChange={(value) => void save("auto_start", value)} />
      </fieldset>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" size="sm" variant="outline" onClick={() => void checkHealth()} disabled={checking || !ready}>
          {checking ? <Loader2 className="size-3 animate-spin" /> : <CircleGauge className="size-3" />}
          接続確認
        </Button>
        {status && <span role="status" className="text-xs text-muted-foreground">{status}</span>}
      </div>
      {message && <SettingsInlineNotice tone={message.includes("失敗") || message.includes("できません") ? "error" : "neutral"}>{message}</SettingsInlineNotice>}
    </SettingsDisclosure>
  );
}
