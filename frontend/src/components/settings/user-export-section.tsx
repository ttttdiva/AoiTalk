"use client";

import { useState, useCallback, useRef } from "react";
import { SettingsDisclosure } from "./settings-disclosure";
import { SettingsInlineNotice, describeSettingsSaveError } from "./settings-connection";
import { Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { HelpPopover } from "@/components/ui/help-popover";
import {
  Download,
  Upload,
  Loader2,
  FileJson,
} from "lucide-react";

interface UserInfo {
  id: string;
  username: string;
  email: string | null;
  display_name: string | null;
  role: string | null;
  is_active: boolean | null;
  created_at: string | null;
}

async function apiFetch<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail || res.statusText);
  }
  return res.json();
}

export function UserExportSection() {
  const [exportError, setExportError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState<string | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [defaultPassword, setDefaultPassword] = useState("");
  const [showDefaultPassword, setShowDefaultPassword] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // Next.js の POST /api/users が 6〜1024 文字の password を必須にしている。
  const passwordReady = defaultPassword.length >= 6 && defaultPassword.length <= 1024;

  const handleExport = useCallback(async () => {
    setExporting(true);
    setExportError(null);
    try {
      const users = await apiFetch<UserInfo[]>("/api/users");
      const exportData = {
        version: 1,
        exported_at: new Date().toISOString(),
        users: users.map((u) => ({
          username: u.username,
          email: u.email,
          display_name: u.display_name,
          role: u.role,
          is_active: u.is_active,
        })),
      };
      const blob = new Blob([JSON.stringify(exportData, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `users_export_${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(describeSettingsSaveError(err, "エクスポートに失敗しました"));
    } finally {
      setExporting(false);
    }
  }, []);

  const handleImportFile = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      if (!file) return;

      setImporting(true);
      setImportResult(null);
      setImportError(null);

      try {
        const text = await file.text();
        const data = JSON.parse(text);

        if (!data.users || !Array.isArray(data.users)) {
          throw new Error("無効なファイル形式です。users配列が必要です");
        }

        let created = 0;
        let skipped = 0;
        const errors: string[] = [];

        for (const user of data.users) {
          if (!user.username) {
            errors.push("usernameが空のエントリをスキップ");
            skipped++;
            continue;
          }
          try {
            await apiFetch("/api/users", {
              method: "POST",
              body: JSON.stringify({
                username: user.username,
                password: defaultPassword,
                role: user.role || "user",
                email: user.email || undefined,
                display_name: user.display_name || undefined,
              }),
            });
            created++;
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            if (msg.includes("exists") || msg.includes("既に")) {
              skipped++;
            } else {
              errors.push(`${user.username}: ${describeSettingsSaveError(err, "取り込めませんでした")}`);
            }
          }
        }

        let result = `作成: ${created}件、スキップ: ${skipped}件`;
        if (errors.length > 0) {
          result += `\nエラー: ${errors.join(", ")}`;
        }
        setImportResult(result);
      } catch (err) {
        setImportError(describeSettingsSaveError(err, "インポートに失敗しました"));
      } finally {
        setImporting(false);
        // ファイル入力をリセット
        if (fileInputRef.current) fileInputRef.current.value = "";
      }
    },
    [defaultPassword]
  );

  return (
    <SettingsDisclosure
      title="ユーザーインポート/エクスポート"
      icon={<FileJson className="size-4" />}
      id="user-export"
      targetId="user-export"
      contentClassName="space-y-4"
    >
      <>
          {/* エクスポート */}
          <div className="space-y-2">
            <Label className="text-xs font-medium">エクスポート</Label>
            <p className="text-xs text-muted-foreground">
              全ユーザー情報をJSONファイルとしてダウンロードします（パスワードは含まれません）
            </p>
            <Button
              variant="outline"
              size="sm"
              onClick={handleExport}
              disabled={exporting}
            >
              {exporting ? (
                <Loader2 className="size-3 animate-spin mr-1" />
              ) : (
                <Download className="size-3 mr-1" />
              )}
              エクスポート
            </Button>
            {exportError && (
              <SettingsInlineNotice tone="error">{exportError}</SettingsInlineNotice>
            )}
          </div>

          {/* インポート */}
          <div className="space-y-2">
            <div className="inline-flex items-center gap-1">
              <Label className="text-xs font-medium">インポート</Label>
              <HelpPopover label="ユーザーインポート">JSONファイルからユーザーを一括作成します。既存ユーザーはスキップされます。</HelpPopover>
            </div>
            <div className="flex items-end gap-2">
              <div className="space-y-1">
                <Label className="text-[10px] text-muted-foreground">
                  初期パスワード
                </Label>
                <div className="relative w-72 max-w-full">
                  <Input
                    type={showDefaultPassword ? "text" : "password"}
                    value={defaultPassword}
                    onChange={(e) => setDefaultPassword(e.target.value)}
                    className="h-8 w-full pr-9"
                    placeholder="インポートするユーザーの初期パスワード"
                    autoComplete="new-password"
                  />
                  <button
                    type="button"
                    className="absolute inset-y-0 right-0 flex w-8 items-center justify-center text-muted-foreground hover:text-foreground"
                    aria-label={showDefaultPassword ? "パスワードを隠す" : "パスワードを表示"}
                    aria-pressed={showDefaultPassword}
                    onClick={() => setShowDefaultPassword((prev) => !prev)}
                  >
                    {showDefaultPassword ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                  </button>
                </div>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => fileInputRef.current?.click()}
                disabled={importing || !passwordReady}
              >
                {importing ? (
                  <Loader2 className="size-3 animate-spin mr-1" />
                ) : (
                  <Upload className="size-3 mr-1" />
                )}
                JSONファイルを選択
              </Button>
              <input
                ref={fileInputRef}
                type="file"
                accept=".json"
                className="hidden"
                onChange={handleImportFile}
              />
            </div>
            {!passwordReady && (
              <SettingsInlineNotice tone="neutral">
                インポートするユーザーの初期パスワードを入力してください（6 文字以上）。
              </SettingsInlineNotice>
            )}
            {importResult && (
              <p className="text-xs text-green-600 dark:text-green-400 whitespace-pre-line">
                {importResult}
              </p>
            )}
            {importError && (
              <SettingsInlineNotice tone="error">{importError}</SettingsInlineNotice>
            )}
          </div>
      </>
    </SettingsDisclosure>
  );
}
