"use client";

import { useRef, type ReactNode, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { HelpPopover } from "@/components/ui/help-popover";
import { cn } from "@/lib/utils";

/** AoiDots 設定の各カテゴリで共通の見出し（18px＋？＋右端の操作）と状態行。 */
export function SettingsSectionHeader({ id, title, help, status, actions }: {
  id?: string;
  title: string;
  help?: ReactNode;
  status?: ReactNode;
  actions?: ReactNode;
}) {
  return <div className="space-y-1 pb-3" data-testid="aoidots-settings-header">
    <div className="flex min-h-8 flex-wrap items-center gap-x-2 gap-y-1">
      <h2 id={id} className="text-lg font-semibold tracking-tight">{title}</h2>
      {help ? <HelpPopover label={title}>{help}</HelpPopover> : null}
      {actions ? <div className="ml-auto flex items-center gap-2">{actions}</div> : null}
    </div>
    {status ? <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">{status}</div> : null}
  </div>;
}

/** 行フォームの 1 行。ラベル 15rem｜操作は右寄せ。狭い画面では縦に積む。 */
export function SettingRow({ label, htmlFor, labelId, help, children, note }: {
  label: string;
  htmlFor?: string;
  labelId?: string;
  help?: ReactNode;
  children: ReactNode;
  note?: ReactNode;
}) {
  return <div className="grid min-h-11 grid-cols-1 items-center gap-x-4 gap-y-1 py-2.5 sm:grid-cols-[15rem_minmax(0,1fr)]">
    <div className="flex min-w-0 items-center gap-1 text-sm">
      {htmlFor ? <label htmlFor={htmlFor} id={labelId}>{label}</label> : <span id={labelId}>{label}</span>}
      {help ? <HelpPopover label={label}>{help}</HelpPopover> : null}
    </div>
    <div className="flex min-w-0 flex-wrap items-center gap-2 sm:justify-end">{children}</div>
    {note ? <div className="text-xs text-muted-foreground sm:col-span-2">{note}</div> : null}
  </div>;
}

/** 群の見出し（12px muted）。行フォームの区切り。 */
export function SettingGroupLabel({ children }: { children: ReactNode }) {
  return <div className="pb-0.5 pt-4 text-xs font-medium text-muted-foreground first:pt-0">{children}</div>;
}

/**
 * role=switch のトグル。label は読み上げ名、text は見た目の補足（オン/オフ等）。
 * pending（保存中）はフォーカスを保ったまま操作だけを止める（disabled にするとフォーカスが外れる）。
 */
export function SettingSwitch({ label, checked, disabled, pending, onClick, text, className }: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  pending?: boolean;
  onClick: () => void;
  text?: ReactNode;
  className?: string;
}) {
  return <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} aria-disabled={pending || undefined} aria-busy={pending || undefined} onClick={() => { if (!pending) onClick(); }}
    className={cn("group inline-flex min-h-8 shrink-0 items-center gap-2 rounded px-1 text-xs text-muted-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50 aria-disabled:cursor-progress aria-disabled:opacity-60", className)}>
    {text ? <span aria-hidden="true" className="min-w-[2.5em] text-right tabular-nums group-aria-checked:text-foreground">{text}</span> : null}
    <span aria-hidden="true" className="flex h-5 w-9 items-center rounded-full bg-muted-foreground/60 p-0.5 transition-colors group-aria-checked:bg-primary">
      <span className="size-4 rounded-full bg-white shadow-sm transition-transform group-aria-checked:translate-x-4" />
    </span>
  </button>;
}

/** 2〜3 択のセグメント。aria-pressed のボタン群で、左右キーで選択を移す。 */
export function SegmentedControl<T extends string>({ label, value, options, disabled, pending, onChange }: {
  label: string;
  value: T;
  options: readonly { value: T; label: string }[];
  disabled?: boolean;
  pending?: boolean;
  onChange: (value: T) => void;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (pending || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const index = Math.max(0, options.findIndex(option => option.value === value));
    const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
      : (index + (event.key === "ArrowRight" ? 1 : -1) + options.length) % options.length;
    if (options[next].value !== value) onChange(options[next].value);
    refs.current[next]?.focus();
  };
  return <div role="group" aria-label={label} aria-busy={pending || undefined} onKeyDown={disabled ? undefined : onKeyDown} className="inline-flex shrink-0 rounded-[7px] bg-muted p-0.5 text-xs">
    {options.map((option, i) => <button key={option.value} ref={node => { refs.current[i] = node; }} type="button" aria-pressed={value === option.value}
      tabIndex={value === option.value ? 0 : -1} disabled={disabled} aria-disabled={pending || undefined} onClick={() => { if (!pending && value !== option.value) onChange(option.value); }}
      className="rounded-[5px] px-3 py-1 text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50 aria-disabled:cursor-progress aria-pressed:bg-background aria-pressed:font-medium aria-pressed:text-foreground aria-pressed:shadow-sm">
      {option.label}
    </button>)}
  </div>;
}
