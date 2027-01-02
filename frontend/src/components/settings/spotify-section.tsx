"use client";

import { useCallback, useEffect, useState } from "react";
import useSWR from "swr";
import { Music2 } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { SettingsInlineNotice, describeSettingsReadError, describeSettingsSaveError } from "@/components/settings/settings-connection";
import { SettingsDisclosure, SettingsToggleField } from "@/components/settings/settings-disclosure";
import { Skeleton } from "@/components/ui/skeleton";

interface SettingsPayload {
  settings?: {
    /** Canonical shared-integration settings (schema v3). */
    integrations?: { spotify?: { enabled?: boolean } };
    /** Legacy read-only fallback for settings created before schema v3. */
    spotify?: { enabled?: boolean };
  };
}

async function pyFetch<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/python-proxy${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail || `API Error: ${res.status}`);
  }
  return res.json();
}

interface SpotifyState {
  enabled: boolean | null;
}

// Spotify is a shared integration, not an Agent/Team toggle.  It is disabled
// by default when no canonical value has been persisted yet.
const INITIAL_SPOTIFY_STATE: SpotifyState = { enabled: null };

export function SpotifySection() {
  const [expanded, setExpanded] = useState(false);
  // Spotify設定（サーバー状態）は SWR で管理。取得タイミングは従来どおりマウント時に
  // 駆動するため自動 revalidation は無効化する。取得失敗時は従来同様に直前値を保持する。
  // A failed read throws, so the section shows 「取得できませんでした」 instead of a switch that looks OFF.
  const { data = INITIAL_SPOTIFY_STATE, error: spotifyError, mutate: mutateSpotify } = useSWR<SpotifyState>(
    "settings/spotify",
    async () => {
      {
        const payload = await pyFetch<SettingsPayload>("/settings");
        return {
          // Read the v3 location first.  Legacy locations are accepted only
          // while reading so existing installs can be migrated without
          // keeping their old write paths alive.
          enabled:
            payload.settings?.integrations?.spotify?.enabled
            ?? payload.settings?.spotify?.enabled
            ?? false,
        };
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
  const { enabled } = data;
  const loadFailed = !!spotifyError;
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  const loadSettings = useCallback(async () => {
    setLoading(true);
    try {
      await mutateSpotify();
    } catch {
      // Shown from `spotifyError`.
    } finally {
      setLoading(false);
    }
  }, [mutateSpotify]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  const updateSetting = useCallback(async (value: boolean) => {
    // 楽観的更新：保存中はローカルキャッシュを即時反映する。
    await mutateSpotify(
      (current = INITIAL_SPOTIFY_STATE) => ({ ...current, enabled: value }),
      { revalidate: false },
    );
    setSaving(true);
    try {
      await pyFetch("/settings", {
        method: "PATCH",
        // Canonical v3 setting.  Never write spotify.enabled or
        // agents.spotify.enabled from this UI.
        body: JSON.stringify({ key: "integrations.spotify.enabled", value }),
      });
      toast.success("Spotify設定を保存しました");
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "Spotify設定を保存できませんでした。"));
      void mutateSpotify();
    } finally {
      setSaving(false);
    }
  }, [mutateSpotify]);

  return (
    <SettingsDisclosure
      id="spotify"
      targetId="spotify"
      title="Spotify"
      icon={<Music2 className="size-4" />}
      summary={
        enabled === null || loadFailed ? null : (
          <Badge variant={enabled ? "default" : "secondary"}>{enabled ? "ON" : "OFF"}</Badge>
        )
      }
      open={expanded}
      onOpenChange={setExpanded}
    >
          {loading ? (
            <Skeleton className="h-8 w-64 rounded" />
          ) : loadFailed ? (
            <SettingsInlineNotice
              tone="error"
              action={{ label: "再読み込み", onClick: () => void loadSettings() }}
            >
              {describeSettingsReadError(spotifyError, "Spotify設定")}
            </SettingsInlineNotice>
          ) : (
            <SettingsToggleField
              label="Spotify連携を有効にする"
              help="Spotifyの検索、再生制御、キーワード検出をアプリ全体で利用します。"
              checked={enabled === true}
              disabled={saving || enabled === null}
              onCheckedChange={(value) => void updateSetting(value)}
            />
          )}
    </SettingsDisclosure>
  );
}
