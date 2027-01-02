"use client";

import { ArrowLeftRight } from "lucide-react";
import { useFileTransferCompatibilityPreference } from "@/lib/file-transfer-preference";
import { SettingsInlineNotice } from "./settings-connection";
import { SettingsSwitch, SettingsSwitchRow } from "./settings-disclosure";

export function FileTransferSettings() {
  const { enabled, hydrated, saveError, setEnabled } =
    useFileTransferCompatibilityPreference();

  return (
    <SettingsSwitchRow
      title="転送互換モード"
      icon={<ArrowLeftRight className="size-4" aria-hidden="true" />}
      id="file-transfer-compatibility"
      targetId="file-transfer-compatibility"
      help="接続環境に合わせてファイル転送の通信方式を切り替えます。ファイル名・形式・内容は保持します。設定はこのブラウザに保存されます。64MiBを超える転送は通常方式を利用します。"
      control={
        <SettingsSwitch
          label="互換方式を利用する"
          checked={enabled === true}
          disabled={!hydrated}
          onCheckedChange={setEnabled}
        />
      }
    >
      {saveError ? (
        <SettingsInlineNotice tone="error">{saveError}</SettingsInlineNotice>
      ) : null}
    </SettingsSwitchRow>
  );
}
