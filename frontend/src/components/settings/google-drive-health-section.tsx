"use client";

import { useCallback, useEffect, useState } from "react";
import { Database, Link2, RefreshCw, Unplug } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SettingsDisclosure } from "@/components/settings/settings-disclosure";
import { withBasePath, PUBLIC_BASE_PATH } from "@/lib/base-path";

import { toast } from "sonner";
import type { components } from "@/lib/api-types.gen";

type Status = components["schemas"]["DriveHealthSettings"];
type Folder = components["schemas"]["DriveHealthFolder"];

const errors: Record<string, string> = {
  oauth_not_configured: "サーバーのGoogle OAuth設定が不足しています。",
  drive_permission_or_api_disabled: "Google CloudでDrive APIが有効か、読み取り権限が許可されたか確認してください。",
  reauthorization_required: "Googleとの再連携が必要です。",
  oauth_not_completed: "Googleの認可が完了しませんでした。",
  offline_drive_consent_required: "継続アクセスに必要なGoogle Driveの権限がありません。",
  invalid_oauth_state: "連携の有効期限切れです。もう一度お試しください。",
  web_session_required: "同じブラウザでAoiTalkにログインしてから、もう一度連携してください。",
  google_unavailable: "Google APIへ接続できません。",
  health_folder_missing: "同期対象のHealth Syncフォルダが見つかりません。",
  select_health_folders: "同期対象のフォルダを選択してください。",
  invalid_folder_selection: "フォルダ一覧を更新して選び直してください。",
  export_changed_during_download: "同期中にファイルが更新されました。次回再試行します。",
  export_too_large: "取り込み上限を超えるCSVがあります。",
  drive_download_failed: "CSVを取得できません。",
  drive_unavailable: "Google Driveから情報を取得できません。",
  sync_not_enabled: "自動同期を有効にしてください。",
};
const describe = (value: string) => errors[value] ?? "Google Drive連携に失敗しました。";

async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(withBasePath("/api/python-proxy/personal-health-drive" + path), {
    method,
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    ...(method === "GET" ? {} : { body: JSON.stringify(body ?? {}) }),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(describe(typeof payload.detail === "string" ? payload.detail : ""));
  }
  return response.json() as Promise<T>;
}

export function GoogleDriveHealthSection() {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [autoSync, setAutoSync] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadedFolders, setLoadedFolders] = useState(false);

  const refresh = useCallback(async () => {
    const next = await request<Status>("/settings");
    setStatus(next);
    setSelected(next.folder_ids);
    setAutoSync(next.folder_ids.length ? next.enabled : true);
    return next;
  }, []);
  const loadFolders = useCallback(async (existing: string[]) => {
    const items = await request<Folder[]>("/folders");
    setFolders(items);
    setLoadedFolders(true);
    const available = new Set(items.map((item) => item.id));
    setSelected(existing.length ? existing.filter((id) => available.has(id)) : items.map((item) => item.id));
  }, []);
  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (e) { setError(e instanceof Error ? e.message : "接続できません。"); }
    finally { setBusy(false); }
  }, []);

  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      void run(async () => {
        const next = await refresh();
        if (next.connected) await loadFolders(next.folder_ids);
      });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [open, run, refresh, loadFolders]);

  useEffect(() => {
    const url = new URL(window.location.href);
    const result = url.searchParams.get("health_drive");
    if (!result) return;
    url.searchParams.delete("health_drive");
    if (result === "complete") {
      const handoff = new URLSearchParams(url.hash.slice(1));
      url.hash = "google-drive-health";
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
      void Promise.resolve().then(() => run(async () => {
        await request<Status>("/complete", "POST", {
          state: handoff.get("state") ?? "",
          code: handoff.get("code") || null,
          error: handoff.get("error") || null,
        });
        const next = await refresh();
        if (next.connected) await loadFolders(next.folder_ids);
        toast.success("Google Driveに接続しました。");
        window.dispatchEvent(new CustomEvent("settings:open-target", { detail: "google-drive-health" }));
      }));
      return;
    }
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    window.dispatchEvent(new CustomEvent("settings:open-target", { detail: "google-drive-health" }));
    if (result === "connected") toast.success("Google Driveに接続しました。");
    else toast.error(describe(result));
  }, [run, refresh, loadFolders]);

  const connect = () => void run(async () => {
    const result = await request<{ authorization_url: string }>("/connect", "POST");
    const redirect = new URL(result.authorization_url).searchParams.get("redirect_uri");
    if (!redirect) throw new Error("Google OAuthのコールバックURLが設定されていません。");
    const callback = new URL(redirect);
    const localHandoff = window.location.origin === "http://127.0.0.1:3002" &&
      callback.origin === "http://127.0.0.1:3000" &&
      callback.pathname === "/api/google-calendar/oauth/callback";
    if (!localHandoff && (callback.origin !== window.location.origin ||
        (PUBLIC_BASE_PATH && !callback.pathname.startsWith(PUBLIC_BASE_PATH + "/")))) {
      throw new Error("Google OAuthのコールバックURLが現在のAoiTalkのURLと一致しません。管理者が登録済みのコールバックURLを設定してください。");
    }
    window.location.assign(result.authorization_url);
  });

  const save = () => void run(async () => {
    const next = await request<Status>("/settings", "PATCH", {
      folder_ids: selected, enabled: autoSync,
    });
    setStatus(next);
    toast.success("健康データの同期設定を保存しました。");
    if (next.enabled) {
      setStatus(await request<Status>("/sync", "POST"));
    }
  });
  const disconnect = (deleteHistory: boolean) => {
    if (deleteHistory && !window.confirm("AoiTalk内に保存した健康データをすべて削除し、Google Drive連携を解除しますか？ Google Drive上のファイルは削除しません。")) return;
    void run(async () => {
      setStatus(await request<Status>("/disconnect", "POST", { delete_history: deleteHistory }));
      setFolders([]); setSelected([]); setLoadedFolders(false);
      toast.success(deleteHistory ? "保存データを削除しました。" : "接続を解除しました。");
    });
  };

  return (
    <SettingsDisclosure
      id="google-drive-health" targetId="google-drive-health" title="Google Drive（健康データ）"
      icon={<Database className="size-4" />}
      open={open} onOpenChange={setOpen}
      summary={status ? <Badge variant="secondary">{status.connected ? status.enabled ? "自動同期ON" : "接続済み" : "未接続"}</Badge> : undefined}
      help="Health Syncが出力するCSVをサーバーが定期取得します。Google側ではDrive全体の読み取り権限が必要ですが、AoiTalkは選択されたHealth Syncフォルダのみを取得し、Driveへの書き込みは行いません。"
    >
      <div className="space-y-3 text-sm">
        {error && <p role="alert" className="text-destructive">{error}</p>}
        {!status && <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(async () => { await refresh(); })}>状態を取得</Button>}
        {status && !status.configured && <p className="text-muted-foreground">Google OAuthのサーバー設定が必要です。</p>}
        {status && !status.connected && (
          <>
            <p className="text-muted-foreground">読み取り専用でGoogle Driveに接続します。Googleの同意画面では全ファイルの閲覧・ダウンロード権限が表示されます。</p>
            <Button size="sm" disabled={busy || !status.configured} onClick={connect}><Link2 className="size-4" />Googleと連携</Button>
          </>
        )}
        {status?.connected && (
          <>
            {status.email && <p>アカウント：{status.email}</p>}
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted-foreground">
              <span>保存済み {status.imported_files} ファイル</span>
              <span>最終同期 {status.last_sync_at ? new Date(status.last_sync_at).toLocaleString("ja-JP") : "未実施"}</span>
            </div>
            {status.sync_status !== "idle" && status.sync_status !== "ok" && (
              <p className="text-muted-foreground">{status.sync_status === "partial" ? "残りのファイルを順次同期します。" : describe(status.sync_status)}</p>
            )}
            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <p className="font-medium">同期対象</p>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => loadFolders(selected))}><RefreshCw className="size-4" />更新</Button>
              </div>
              {loadedFolders && folders.length === 0 && <p className="text-muted-foreground">Health Syncフォルダが見つかりません。</p>}
              {folders.map((folder) => (
                <label key={folder.id} className="flex items-center gap-2 min-w-0">
                  <Checkbox checked={selected.includes(folder.id)} disabled={busy} aria-label={folder.name}
                    onCheckedChange={(checked) => setSelected((current) => checked ? [...current, folder.id] : current.filter((id) => id !== folder.id))} />
                  <span className="break-all">{folder.name}</span>
                </label>
              ))}
            </div>
            <label className="flex items-center gap-2"><Checkbox checked={autoSync} onCheckedChange={setAutoSync} disabled={busy} aria-label="サーバーで自動同期" />サーバーで自動同期</label>
            <p className="text-xs text-muted-foreground">取り込んだCSVは暗号化して保存します。健康統計とAIの会話への活用は未対応です。</p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={busy || (autoSync && !selected.length)} onClick={save}>保存・同期</Button>
              <Button size="sm" variant="outline" disabled={busy || !status.enabled} onClick={() => void run(async () => setStatus(await request<Status>("/sync", "POST")))}>今すぐ同期</Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={connect}>再連携</Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => disconnect(false)}><Unplug className="size-4" />解除</Button>
            </div>
          </>
        )}
        {status && status.imported_files > 0 && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => disconnect(true)}>保存データを削除して解除</Button>
        )}
        {busy && <p role="status" className="text-xs text-muted-foreground">処理中…</p>}
      </div>
    </SettingsDisclosure>
  );
}
