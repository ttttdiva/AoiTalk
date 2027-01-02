"use client";

import { Bot } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useOptionalAoiDots } from "./aoidots-context";
import { AOIDOTS_SHORTCUT } from "./use-aoidots-shortcut";

/** ヘッダーの AoiDots ボタン。Alt+Shift+D と同じ開閉。 */
export function AoiDotsToggleButton() {
  const aoiDots = useOptionalAoiDots();
  if (!aoiDots) return null;
  const { open, toggle, attention, workspaceActive, setChatMode } = aoiDots;
  const visible = open || workspaceActive;
  const label = visible ? "AoiDotsを閉じる" : "AoiDotsを開く";
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            type="button"
            data-testid="aoidots-toggle"
            data-aoidots-open={visible ? "true" : "false"}
            aria-label={label}
            aria-pressed={visible}
            aria-keyshortcuts={AOIDOTS_SHORTCUT}
            onClick={workspaceActive ? () => setChatMode(false) : toggle}
            className={`relative inline-flex size-8 shrink-0 items-center justify-center rounded-md border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
              visible
                ? "border-primary/50 bg-primary/10 text-primary"
                : "border-border/70 text-muted-foreground hover:bg-accent hover:text-foreground"
            }`}
          />
        }
      >
        <Bot className="size-4" aria-hidden="true" />
        {attention && !visible ? (
          <span
            className="absolute -right-0.5 -top-0.5 size-2 rounded-full bg-primary ring-2 ring-background"
            data-testid="aoidots-attention"
            aria-hidden="true"
          />
        ) : null}
      </TooltipTrigger>
      <TooltipContent side="bottom" sideOffset={6}>
        <span>{label}</span>
        <kbd
          data-slot="kbd"
          className="rounded border border-current/30 px-1 py-0.5 font-mono text-[10px]"
        >
          {AOIDOTS_SHORTCUT}
        </kbd>
      </TooltipContent>
    </Tooltip>
  );
}
