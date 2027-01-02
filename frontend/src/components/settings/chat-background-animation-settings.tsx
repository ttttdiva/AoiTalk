"use client";

import { useChatBackgroundPreference } from "@/lib/chat-background-preference";
import { Waves } from "lucide-react";
import { SettingsInlineNotice } from "./settings-connection";
import { SettingsSwitch, SettingsSwitchRow } from "./settings-disclosure";

export function ChatBackgroundAnimationSettings() {
  const { enabled, hydrated, saveError, setEnabled } =
    useChatBackgroundPreference();

  return (
    <SettingsSwitchRow
      title="チャット背景アニメーション"
      icon={<Waves className="size-4" aria-hidden="true" />}
      id="chat-background-animation"
      targetId="chat-background-animation"
      help="チャットの背面に低コントラストの波模様を表示します。端末単位で保存され、動きを減らす設定が有効な場合は停止します。"
      control={
        <SettingsSwitch
          label="波模様を表示する"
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
