"use client";

import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import { useUserSettings } from "@/contexts/user-settings-context";
import {
  normalizeEditorLinkDefaultDisplayMode,
  type EditorLinkDefaultDisplayMode,
} from "@/lib/user-settings";
import { Link2 } from "lucide-react";
import { SettingsDisclosure } from "./settings-disclosure";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

const DISPLAY_MODE_LABELS: Record<EditorLinkDefaultDisplayMode, string> = {
  embed: "埋め込みカード",
  link: "通常リンク",
};

export function EditorSettingsSection() {
  const { editorLinkDefaultDisplayMode, patch } = useUserSettings();
  const [expanded, setExpanded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const handleModeChange = async (value: string | null) => {
    const next = normalizeEditorLinkDefaultDisplayMode(value);
    if (next === editorLinkDefaultDisplayMode) return;

    setSaving(true);
    setFeedback(null);
    try {
      await patch({
        editor: {
          link_default_display_mode: next,
        },
      });
      setFeedback("エディタ設定を保存しました。");
    } catch (error) {
      setFeedback(describeSettingsSaveError(error, "保存に失敗しました。"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <SettingsDisclosure
      title="埋め込みカード"
      icon={<Link2 className="size-4" />}
      id="editor-settings"
      targetId="editor-settings"
      help="エディタ内で使用するURLカードの既定表示を変更します。"
      summary={
        <Badge variant="secondary">
          {editorLinkDefaultDisplayMode === "embed" ? "カード表示" : "通常リンク"}
        </Badge>
      }
      open={expanded}
      onOpenChange={setExpanded}
    >
      {feedback && <p role="status" className="text-xs text-muted-foreground">{feedback}</p>}
      <div className="space-y-2">
        <Label className="text-xs">URL の既定表示</Label>
        <Select
          value={editorLinkDefaultDisplayMode}
          onValueChange={handleModeChange}
          disabled={saving}
        >
          <SelectTrigger className="w-48">
            <span>{DISPLAY_MODE_LABELS[editorLinkDefaultDisplayMode]}</span>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="embed">{DISPLAY_MODE_LABELS.embed}</SelectItem>
            <SelectItem value="link">{DISPLAY_MODE_LABELS.link}</SelectItem>
          </SelectContent>
        </Select>
      </div>
    </SettingsDisclosure>
  );
}
