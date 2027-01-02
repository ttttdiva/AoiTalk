"use client";

import { useOptionalAoiDots } from "./aoidots-context";

/** The mode changes the workspace, not the identity of an ordinary Chat turn. */
export function AoiDotsChatModeSwitch() {
  const dots = useOptionalAoiDots();
  if (!dots) return null;
  const enabled = dots.workspaceActive;
  return (
    <button type="button" role="switch" aria-checked={enabled} aria-label="AoiDots"
      aria-keyshortcuts="Alt+Shift+D" title="Alt + Shift + D" data-testid="aoidots-chat-mode"
      onClick={dots.toggleChatMode}
      className="inline-flex h-8 shrink-0 items-center gap-2 rounded-md px-2 text-xs font-semibold text-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      AoiDots
      <span aria-hidden="true" className={"relative h-[18px] w-8 rounded-full transition-colors " + (enabled ? "bg-primary" : "bg-muted-foreground/40")}>
        <span className={"absolute top-[3px] size-3 rounded-full transition-transform " + (enabled ? "left-[3px] translate-x-3.5 bg-primary-foreground" : "left-[3px] bg-background")} />
      </span>
    </button>
  );
}
