"use client";

import * as React from "react";
import { ChevronDownIcon } from "lucide-react";

import { cn } from "@/lib/utils";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";

export type SearchableSelectOption = {
  value: string;
  label: string;
  description?: string;
  keywords?: string[];
  disabled?: boolean;
  /** 閉じたトリガーに出す文言（行は短いモデル名だけにし、トリガーには提供元・区分まで出す）。 */
  selectedLabel?: string;
  /** 読み上げ用の名前（行の見た目は短いまま、区分まで含める）。 */
  accessibleLabel?: string;
};

export type SearchableSelectGroup = {
  label: string;
  options: SearchableSelectOption[];
};

export type SearchableSelectProps = {
  value: string;
  onValueChange: (value: string) => void;
  groups: SearchableSelectGroup[];
  placeholder?: string;
  searchPlaceholder?: string;
  emptyText?: string;
  disabled?: boolean;
  size?: "default" | "sm";
  className?: string;
  id?: string;
  "aria-label": string;
  /** 外から開閉を管理する場合（キーボード巡回する親パネルなど）。 */
  open?: boolean;
  /** 開いた状態で描画する（追加用のピッカーなど、開くこと自体が目的の場面）。 */
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean, details?: { reason?: string }) => void;
  /** トリガーのbuttonへそのまま渡す属性（data-*、onFocus、onKeyDownCapture など）。 */
  triggerProps?: React.ButtonHTMLAttributes<HTMLButtonElement> & Record<`data-${string}`, string | undefined>;
  /** 検索欄が空のときだけ呼ばれる、リスト内のキー入力フック。 */
  onContentKeyDownCapture?: React.KeyboardEventHandler<HTMLDivElement>;
};

/** 要素を最初に現れた順のままグループへ振り分ける。 */
export function groupSearchableOptions<T>(
  items: T[],
  groupOf: (item: T) => string,
  optionOf: (item: T) => SearchableSelectOption,
): SearchableSelectGroup[] {
  const groups: SearchableSelectGroup[] = [];
  const index = new Map<string, SearchableSelectGroup>();
  for (const item of items) {
    const label = groupOf(item);
    let group = index.get(label);
    if (!group) {
      group = { label, options: [] };
      index.set(label, group);
      groups.push(group);
    }
    group.options.push(optionOf(item));
  }
  return groups;
}

/** 一度に描画する選択肢の総数の上限。超えた分は「さらに N 件」と出し、検索で絞り込む。 */
const RENDER_CAP = 200;
/** 各グループで、まず見せる件数。すべてのグループの見出しが検索なしで見えるようにする。残りは「さらに N 件」で開く。 */
const GROUP_PREVIEW = 8;
/** 現在の値が候補に無いときに先頭へ足すグループ名。 */
const CURRENT_GROUP_LABEL = "現在の設定";

function itemKey(groupIndex: number, value: string) {
  return `${groupIndex}\u0000${value}`;
}

/**
 * 入力で絞り込めるセレクト。モデルのように選択肢が数百件になる箇所で使う。
 * 一致はラベル・値・グループ名・keywordsに対する大文字小文字を区別しない部分一致。
 * 現在の値が候補に無くても、先頭の「現在の設定」に必ず出す。
 */
export function SearchableSelect({
  value,
  onValueChange,
  groups: givenGroups,
  placeholder,
  searchPlaceholder = "モデルを検索",
  emptyText = "一致するモデルがありません",
  disabled,
  size = "default",
  className,
  id,
  "aria-label": ariaLabel,
  open: controlledOpen,
  defaultOpen = false,
  onOpenChange,
  triggerProps,
  onContentKeyDownCapture,
}: SearchableSelectProps) {
  const [innerOpen, setInnerOpen] = React.useState(defaultOpen);
  const open = controlledOpen ?? innerOpen;
  const [search, setSearch] = React.useState("");
  const [picked, setPicked] = React.useState<string | null>(null);
  const [expanded, setExpanded] = React.useState<ReadonlySet<number>>(() => new Set());
  const listId = React.useId();

  const groups = React.useMemo(() => {
    if (value === "" || givenGroups.some((group) => group.options.some((option) => option.value === value))) {
      return givenGroups;
    }
    return [{ label: CURRENT_GROUP_LABEL, options: [{ value, label: value }] }, ...givenGroups];
  }, [givenGroups, value]);

  // 検索用の小文字化は groups が変わったときだけ行う。
  const indexed = React.useMemo(
    () =>
      groups.map((group) => ({
        group,
        groupText: group.label.toLowerCase(),
        options: group.options.map((option) => ({
          option,
          text: `${option.label}\n${option.value}\n${(option.keywords ?? []).join("\n")}`.toLowerCase(),
        })),
      })),
    [groups],
  );

  const selectedLabel = React.useMemo(() => {
    for (const group of groups) {
      const hit = group.options.find((option) => option.value === value);
      if (hit) return hit.selectedLabel ?? hit.label;
    }
    return null;
  }, [groups, value]);

  const query = search.trim().toLowerCase();
  const { visible, overflow } = React.useMemo(() => {
    let budget = RENDER_CAP;
    let skipped = 0;
    const shown: {
      label: string;
      groupIndex: number;
      options: SearchableSelectOption[];
      hidden: number;
    }[] = [];
    indexed.forEach((entry, groupIndex) => {
      const groupHit = query !== "" && entry.groupText.includes(query);
      const options: SearchableSelectOption[] = [];
      let hidden = 0;
      for (const { option, text } of entry.options) {
        if (query !== "" && !groupHit && !text.includes(query)) continue;
        // 現在の値は上限を超えても必ず描画する。
        const room = expanded.has(groupIndex) || options.length < GROUP_PREVIEW;
        if ((budget > 0 && room) || option.value === value) {
          options.push(option);
          budget -= 1;
        } else {
          hidden += 1;
        }
      }
      if (options.length > 0) shown.push({ label: entry.group.label, groupIndex, options, hidden });
      else skipped += hidden;
    });
    return { visible: shown, overflow: skipped };
  }, [expanded, indexed, query, value]);

  const firstEnabledKey = React.useMemo(() => {
    for (const group of visible) {
      const hit = group.options.find((option) => !option.disabled);
      if (hit) return itemKey(group.groupIndex, hit.value);
    }
    return "";
  }, [visible]);

  const selectedKey = React.useMemo(() => {
    for (const group of visible) {
      const hit = group.options.find((option) => option.value === value);
      if (hit) return itemKey(group.groupIndex, hit.value);
    }
    return "";
  }, [visible, value]);

  const handleOpenChange = (next: boolean, details?: { reason?: string }) => {
    setInnerOpen(next);
    setSearch("");
    setPicked(null);
    if (!next) setExpanded(new Set());
    onOpenChange?.(next, details);
  };

  // 矢印やホバーで動かすまでは、現在値（なければ先頭の選べる項目）をアクティブにする。
  const active = picked ?? (query === "" && selectedKey ? selectedKey : firstEnabledKey);

  const viewportRect =
    open && typeof window !== "undefined" ? { x: 0, y: 0, width: window.innerWidth, height: window.innerHeight } : undefined;
  const triggerText = selectedLabel ?? (value !== "" ? value : null);

  return (
    <Popover open={open} onOpenChange={(next, details) => handleOpenChange(next, details)}>
      <PopoverTrigger
        render={
          <button
            {...triggerProps}
            type="button"
            id={id}
            role="combobox"
            aria-label={ariaLabel}
            aria-expanded={open}
            aria-haspopup="listbox"
            aria-controls={open ? listId : undefined}
            title={triggerText ?? undefined}
            data-slot="searchable-select-trigger"
            data-size={size}
            disabled={disabled}
            className={cn(
              "flex w-fit min-w-0 items-center justify-between gap-1.5 rounded-lg border border-input bg-transparent py-2 pr-2 pl-2.5 text-left text-sm whitespace-nowrap transition-colors outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 data-[size=default]:h-8 data-[size=sm]:h-7 data-[size=sm]:rounded-[min(var(--radius-md),10px)] dark:bg-input/30 dark:hover:bg-input/50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
              className,
            )}
          />
        }
      >
        <span
          className={cn(
            "line-clamp-1 min-w-0 flex-1 truncate",
            triggerText === null && "text-muted-foreground",
          )}
        >
          {triggerText ?? placeholder ?? ""}
        </span>
        <ChevronDownIcon className="pointer-events-none size-4 text-muted-foreground" />
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="max-h-(--available-height) w-[max(var(--anchor-width),18rem)] max-w-[calc(100vw-2rem)] min-w-0 gap-0 overflow-hidden p-0"
        collisionPadding={16}
        // ダイアログの中に置かれても、画面全体を境界にして収める（ダイアログの端で切れたり、上が隠れたりしない）。
        collisionBoundary={viewportRect}
        // 下に収まらなければ上へ返すが、左右の別の辺へは回さない（入力欄から離れた位置に出ないように）。
        collisionAvoidance={{ side: "flip", align: "shift", fallbackAxisSide: "none" }}
      >
        <Command
          onKeyDownCapture={(event) => {
            // 検索語の入力中は、矢印キーなどを親へ渡さない（キャレット移動を妨げない）。
            if (search === "") onContentKeyDownCapture?.(event);
          }}
          shouldFilter={false}
          value={active}
          onValueChange={setPicked}
          label={searchPlaceholder}
        >
          <CommandInput
            value={search}
            onValueChange={(next) => {
              setSearch(next);
              setPicked(null);
            }}
            placeholder={searchPlaceholder}
            aria-label={searchPlaceholder}
          />
          <CommandList id={listId} className="max-h-[min(60vh,22rem,calc(var(--available-height,100vh)-4.5rem))] min-h-0">
            {visible.length === 0 ? (
              <CommandEmpty>{emptyText}</CommandEmpty>
            ) : null}
            {visible.map((group) => (
              <CommandGroup key={group.groupIndex} heading={group.label}>
                {group.options.map((option) => (
                  <CommandItem
                    key={option.value}
                    value={itemKey(group.groupIndex, option.value)}
                    className="items-start gap-2 pr-2"
                    disabled={option.disabled}
                    data-checked={option.value === value}
                    aria-current={option.value === value ? "true" : undefined}
                    aria-label={option.accessibleLabel}
                    onSelect={() => {
                      if (option.disabled) return;
                      onValueChange(option.value);
                      handleOpenChange(false);
                    }}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block break-words whitespace-normal">{option.label}</span>
                      {option.description ? (
                        <span className="block text-xs break-words whitespace-normal text-muted-foreground">
                          {option.description}
                        </span>
                      ) : null}
                    </span>
                  </CommandItem>
                ))}
                {group.hidden > 0 ? (
                  <CommandItem
                    value={`${group.groupIndex}\u0000more`}
                    className="text-xs text-muted-foreground"
                    onSelect={() => setExpanded((current) => new Set(current).add(group.groupIndex))}
                  >
                    さらに {group.hidden} 件（クリックで表示・検索で絞り込み）
                  </CommandItem>
                ) : null}
              </CommandGroup>
            ))}
            {overflow > 0 ? (
              <div className="px-3 py-1.5 text-xs text-muted-foreground">
                さらに {overflow} 件（検索で絞り込み）
              </div>
            ) : null}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
