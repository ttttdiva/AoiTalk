"use client";

import { useEffect, useRef } from "react";
import {
  SETTINGS_CATEGORIES,
  type SettingsCategory,
  type SettingsCategoryId,
} from "./settings-target-registry";

export {
  SETTINGS_CATEGORIES,
  type SettingsCategory,
  type SettingsCategoryId,
} from "./settings-target-registry";

/**
 * Settings shows one category at a time. The navigation stays a plain anchor
 * contract (`#category`) so it can be mounted in the Shared Shell workspace
 * slot and as the phone-width chip row; the page owns hash/history updates
 * and the sections' state.
 */
export function getVisibleSettingsCategories(isAdmin: boolean): SettingsCategory[] {
  return SETTINGS_CATEGORIES.filter((category) => !category.adminOnly || isAdmin);
}

const CATEGORY_GROUPS: Array<{ label: string; ids: SettingsCategoryId[] }> = [
  {
    label: "個人",
    ids: ["conversation", "tts-yomi", "appearance", "input", "notifications", "account"],
  },
  { label: "連携と権限", ids: ["knowledge", "integrations", "tool-permissions"] },
  { label: "管理", ids: ["admin", "support"] },
];

function useCategoryClick(onSelect?: (category: SettingsCategoryId) => void) {
  return (event: React.MouseEvent<HTMLAnchorElement>, id: SettingsCategoryId) => {
    // The page owns hash/history updates and the single scroll operation.
    // Keep the href for copy/link semantics, but do not let native hash
    // scrolling race that handler.
    if (!onSelect) return;
    event.preventDefault();
    onSelect(id);
  };
}

export function SettingsCategoryNavigation({
  activeCategory = "conversation",
  isAdmin = false,
  onSelect,
}: {
  activeCategory?: SettingsCategoryId;
  isAdmin?: boolean;
  onSelect?: (category: SettingsCategoryId) => void;
}) {
  const categories = getVisibleSettingsCategories(isAdmin);
  const handleClick = useCategoryClick(onSelect);

  return (
    <nav aria-label="設定カテゴリ" data-settings-slot="category-navigation">
      <div className="space-y-3">
        {CATEGORY_GROUPS.map((group) => {
          const groupCategories = group.ids
            .map((id) => categories.find((category) => category.id === id))
            .filter((category): category is SettingsCategory => Boolean(category));
          if (groupCategories.length === 0) return null;
          return (
            <div key={group.label} className="space-y-0.5">
              <div className="px-2.5 pb-1 text-xs font-medium text-muted-foreground">
                {group.label}
              </div>
              {groupCategories.map(({ id, label, description, icon: Icon }) => {
                const active = id === activeCategory;
                return (
                  <a
                    key={id}
                    href={`#${id}`}
                    data-settings-target={id}
                    aria-current={active ? "location" : undefined}
                    className={[
                      "group relative flex min-h-9 min-w-0 items-center gap-2 rounded-md px-2.5 py-1.5 text-left transition-colors motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-[-2px]",
                      active
                        ? "bg-primary-container font-semibold text-on-primary-container"
                        : "text-foreground hover:bg-accent hover:text-accent-foreground",
                    ].join(" ")}
                    onClick={(event) => handleClick(event, id)}
                  >
                    <Icon className="size-4 shrink-0" aria-hidden="true" />
                    <span className="min-w-0">
                      <span className="block truncate text-[13px] font-medium">{label}</span>
                      <span className="sr-only">{description}</span>
                    </span>
                  </a>
                );
              })}
            </div>
          );
        })}
      </div>
    </nav>
  );
}

/**
 * Phone-width category switcher. The shell keeps the sidebar in a sheet
 * below 768px, so the page shows the same categories as one scrollable row.
 */
export function SettingsCategoryChips({
  activeCategory,
  isAdmin = false,
  onSelect,
  className,
}: {
  activeCategory: SettingsCategoryId;
  isAdmin?: boolean;
  onSelect?: (category: SettingsCategoryId) => void;
  className?: string;
}) {
  const categories = getVisibleSettingsCategories(isAdmin);
  const handleClick = useCategoryClick(onSelect);
  const rowRef = useRef<HTMLDivElement>(null);

  // Keep the selected chip inside the row without moving any outer scroller.
  useEffect(() => {
    const row = rowRef.current;
    const chip = row?.querySelector<HTMLElement>('[aria-current="location"]');
    if (!row || !chip) return;
    const left = chip.offsetLeft - row.offsetLeft;
    const right = left + chip.offsetWidth;
    if (left < row.scrollLeft) row.scrollLeft = Math.max(0, left - 16);
    else if (right > row.scrollLeft + row.clientWidth) {
      row.scrollLeft = right - row.clientWidth + 16;
    }
  }, [activeCategory]);

  return (
    <nav aria-label="設定カテゴリ（一覧）" className={className} data-settings-slot="category-chips">
      <div
        ref={rowRef}
        className="settings-category-chips flex gap-1.5 overflow-x-auto"
      >
        {categories.map(({ id, label }) => {
          const active = id === activeCategory;
          return (
            <a
              key={id}
              href={`#${id}`}
              aria-current={active ? "location" : undefined}
              className={[
                "inline-flex h-8 shrink-0 items-center rounded-full border px-3 text-xs transition-colors",
                active
                  ? "border-primary bg-card font-semibold text-primary"
                  : "border-border bg-card text-muted-foreground hover:text-foreground",
              ].join(" ")}
              onClick={(event) => handleClick(event, id)}
            >
              {label}
            </a>
          );
        })}
      </div>
    </nav>
  );
}
