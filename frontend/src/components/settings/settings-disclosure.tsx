"use client";

import { useEffect, useId, useState, type MouseEvent, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { HelpPopover } from "@/components/ui/help-popover";
import { cn } from "@/lib/utils";

/**
 * One settings row.  Every row in the settings list has the same anatomy:
 *
 *   [icon] title  [summary badges]        [actions] [?] [chevron]
 *
 * The whole header row toggles the row; the header actions and the "?" are
 * separate controls and never toggle it.  The chevron always sits at the
 * right edge so it lines up across rows.
 */
export function SettingsDisclosure({
  title,
  icon,
  summary,
  help,
  actions,
  children,
  contentClassName,
  onOpenChange,
  id,
  targetId,
  open: controlledOpen,
  defaultOpen = false,
}: {
  title: string;
  icon?: ReactNode;
  /** A short state shown while closed, for example 「設定済み」 or 「3 件」. */
  summary?: ReactNode;
  /** 見出し横の「？」に載せる静的な補足説明。 */
  help?: ReactNode;
  /** Small header controls (for example 「追加」) that act without opening. */
  actions?: ReactNode;
  children: ReactNode;
  contentClassName?: string;
  onOpenChange?: (open: boolean) => void;
  /** Stable DOM id for direct settings links and tests. */
  id?: string;
  /** Hash target id. The page can open this disclosure from a deep link. */
  targetId?: string;
  /** Controlled state for page-owned disclosures. */
  open?: boolean;
  /** Initial state when `open` is not controlled. */
  defaultOpen?: boolean;
}) {
  const generatedId = useId().replace(/:/g, "");
  const contentId = `${id || targetId || generatedId}-content`;
  const isControlled = controlledOpen !== undefined;
  const [uncontrolledOpen, setUncontrolledOpen] = useState(defaultOpen);
  const open = isControlled ? controlledOpen : uncontrolledOpen;

  // Deep links may target a disclosure rendered by a child settings section.
  // Listening for this small page-local event avoids pushing page state through
  // every existing section while still making the target deterministic.
  useEffect(() => {
    if (!targetId || typeof window === "undefined") return;
    const handleTargetOpen = (event: Event) => {
      const detail = (event as CustomEvent<string>).detail;
      if (detail !== targetId || open) return;
      if (!isControlled) setUncontrolledOpen(true);
      onOpenChange?.(true);
    };
    window.addEventListener("settings:open-target", handleTargetOpen);
    return () => window.removeEventListener("settings:open-target", handleTargetOpen);
  }, [isControlled, onOpenChange, open, targetId]);

  const toggle = () => {
    const next = !open;
    if (!isControlled) setUncontrolledOpen(next);
    onOpenChange?.(next);
  };

  // The trigger button covers the title area; clicks on the empty part of the
  // row (between the summary and the chevron) toggle as well.
  const handleRowClick = (event: MouseEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement;
    if (target.closest("[data-settings-row-control]")) return;
    if (target.closest("button[aria-controls]")) return;
    toggle();
  };

  return (
    <Card
      id={id}
      data-settings-disclosure="true"
      data-settings-target={targetId}
      size="sm"
      className="rounded-md border-border bg-card py-0"
    >
      <CardHeader className="p-0 !px-0">
        <div
          className={cn("flex min-h-12 cursor-pointer items-center gap-2 pr-3 transition-colors hover:bg-muted has-[>button:focus-visible]:ring-2 has-[>button:focus-visible]:ring-ring has-[>button:focus-visible]:ring-inset", open && "bg-muted/50")}
          onClick={handleRowClick}
          data-settings-row-header
        >
          <button
            type="button"
            className="flex min-h-12 min-w-0 flex-1 items-center gap-2 self-stretch py-2 pl-3 text-left text-sm font-semibold outline-none"
            aria-expanded={open}
            aria-controls={contentId}
            onClick={toggle}
          >
            {icon ? <span className="flex size-4 shrink-0 items-center justify-center text-muted-foreground">{icon}</span> : null}
            <span className="flex min-w-0 flex-1 flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
              <span className="min-w-0 [overflow-wrap:anywhere]">{title}</span>
              {summary ? (
                <span className="flex min-w-0 flex-wrap items-center gap-1 text-xs font-normal text-muted-foreground">{summary}</span>
              ) : null}
            </span>
          </button>
          {actions ? (
            <span className="flex shrink-0 items-center gap-1" data-settings-row-control>
              {actions}
            </span>
          ) : null}
          {help ? (
            <span className="flex shrink-0 items-center" data-settings-row-control>
              <HelpPopover label={title}>{help}</HelpPopover>
            </span>
          ) : null}
          <ChevronDown
            className={cn(
              "size-4 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none",
              open && "rotate-180",
            )}
            aria-hidden="true"
            data-settings-row-chevron
          />
        </div>
      </CardHeader>
      {open && (
        <CardContent
          id={contentId}
          role="region"
          aria-label={`${title}の設定`}
          className={cn("space-y-3 border-t border-border bg-background px-3 py-3", contentClassName)}
        >
          {children}
        </CardContent>
      )}
    </Card>
  );
}

/**
 * A settings row whose only control is one switch or button: same height and
 * edges as a disclosure row, the control where the chevron would be, and no
 * chevron (there is nothing to open).  Longer explanations go in the "?".
 */
export function SettingsSwitchRow({
  title,
  icon,
  help,
  summary,
  control,
  children,
  id,
  targetId,
}: {
  title: string;
  icon?: ReactNode;
  help?: ReactNode;
  summary?: ReactNode;
  /** The switch, checkbox or button, aligned to the right edge. */
  control: ReactNode;
  /** Optional one-line status under the row (a save result, a read failure). */
  children?: ReactNode;
  id?: string;
  targetId?: string;
}) {
  return (
    <div
      id={id}
      data-settings-switch-row="true"
      data-settings-target={targetId}
      className="flex flex-col"
    >
      <div className="flex min-h-12 flex-wrap items-center gap-2 py-2 pl-3 pr-3">
        {icon ? <span className="flex size-4 shrink-0 items-center justify-center text-muted-foreground">{icon}</span> : null}
        <span className="min-w-0 flex-1 text-sm font-semibold [overflow-wrap:anywhere]">{title}</span>
        {help ? (
          <span className="flex shrink-0 items-center">
            <HelpPopover label={title}>{help}</HelpPopover>
          </span>
        ) : null}
        {summary ? <span className="flex min-w-0 flex-wrap items-center gap-1">{summary}</span> : null}
        <span className="ml-auto flex shrink-0 items-center gap-2">{control}</span>
      </div>
      {children ? <div className="px-3 pb-2.5">{children}</div> : null}
    </div>
  );
}

/** The settings on/off switch (the same look everywhere in the list). */
export function SettingsSwitch({
  checked,
  disabled = false,
  onCheckedChange,
  label,
}: {
  checked: boolean;
  disabled?: boolean;
  onCheckedChange: (checked: boolean) => void;
  /** Accessible name, for example 「チャット背景アニメーションを表示する」. */
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "border-primary bg-primary" : "border-input bg-muted",
      )}
      data-settings-switch
    >
      <span
        aria-hidden="true"
        className={cn(
          "absolute left-0.5 size-3.5 rounded-full shadow transition-transform",
          checked ? "translate-x-4 bg-background" : "bg-muted-foreground",
        )}
      />
    </button>
  );
}

/**
 * One on/off line inside an opened row: the label (and a short description)
 * on the left, the switch at the right edge.  Every on/off inside the settings
 * uses this so the controls line up.
 */
export function SettingsToggleField({
  label,
  description,
  help,
  checked,
  disabled = false,
  onCheckedChange,
  switchLabel,
  className,
}: {
  label: ReactNode;
  description?: ReactNode;
  help?: ReactNode;
  checked: boolean;
  disabled?: boolean;
  onCheckedChange: (checked: boolean) => void;
  /** Accessible name of the switch; defaults to the label when it is text. */
  switchLabel?: string;
  className?: string;
}) {
  const accessibleName = switchLabel ?? (typeof label === "string" ? label : "切り替え");
  return (
    <div className={cn("flex items-center justify-between gap-4", className)} data-settings-toggle-field>
      <div className="min-w-0">
        <div className="flex items-center gap-1 text-sm font-medium">
          <span>{label}</span>
          {help ? <HelpPopover label={typeof label === "string" ? label : accessibleName}>{help}</HelpPopover> : null}
        </div>
        {description ? <p className="mt-0.5 text-xs text-muted-foreground">{description}</p> : null}
      </div>
      <SettingsSwitch
        label={accessibleName}
        checked={checked}
        disabled={disabled}
        onCheckedChange={onCheckedChange}
      />
    </div>
  );
}
