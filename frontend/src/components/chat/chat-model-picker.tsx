"use client";
import { ProviderIcon } from "@/components/icons/provider-icons";

/**
 * The chat model picker: one chip in the composer (「モデル名 + effort」) that opens one panel with three columns
 * read left to right — 提供元 → モデル → effort — so every choice and its result stay in view. Picking a model
 * saves provider + model in one step and keeps the panel open on effort; picking a strength saves it and closes.
 *
 * Keyboard (only while the panel is open): ↑↓ move in a column, ←→ move between columns, Enter picks, 1〜9 pick
 * the numbered model (outside the search box), typing a letter starts a search, Esc closes.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ComponentProps, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import Link from "next/link";
import { Check, History, RotateCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { billingPermissionHref } from "@/components/settings/agent-map/agent-map-links";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { useOpenAiFreeModels } from "@/hooks/use-openai-free-models";
import { OPENAI_FREE_UNKNOWN_REASON } from "@/lib/openai-free-models";
import {
  pickerProviders,
  providerHue,
  providerRows,
  readRecentRoutes,
  recentRows,
  recordRecentRoute,
  searchRows,
  shortcutRows,
  type ModelPickerRow,
  type PickerCatalogModel,
  type PickerCatalogProvider,
  type RecentRoute,
} from "@/lib/chat-model-picker";
import { hasRouteBilling, paidPermitted } from "@/lib/model-role-billing";
import { cn } from "@/lib/utils";

export const RECENT_VIEW = "__recent__";

export type ChatModelPickerEffort = {
  options: { value: string; label: string; description?: string }[];
  value: string;
  /** The model takes no strength (the column says so in one line). */
  unsupported: boolean;
  disabled: boolean;
  /** The options are still being read. */
  pending: boolean;
  onChange: (value: string) => void;
};

export type ChatModelPickerSelection = { provider: string; model: string; billing?: "paid" | null };

/** おまかせ: the conversation has no model of its own and the agent's route (窓口の経路) answers. */
export type ChatModelPickerAuto = {
  /** The conversation is on おまかせ now (the row is the chosen one; no model row is). */
  active: boolean;
  /** 「おまかせ（窓口の経路: 通常 4 本 → 予備 5 本）」 */
  label: string;
  /** The route in full (each model in order), on hover. */
  title?: string;
  /** Back to おまかせ (drops the conversation's own model). */
  onPick: () => void;
  /** The row's sub line (「窓口の経路: 通常 n 本 → 予備 m 本」), shown under the label. */
  sub?: string;
};


export type ChatPickerPeople = {
  character?: {
    options: { id: string; label: string; sub?: string; avatarUrl?: string | null }[];
    value: string;
    columnDisabledReason?: string | null;
    status: "ready" | "loading" | "error" | "stale";
    onRetry?: () => void;
    onPick: (id: string) => void;
  };
};

/** モデル側 3 列の出し方。 */
export type ChatPickerModelRegion =
  | { kind: "picker" }
  | { kind: "status"; message: string; tone: "loading" | "error"; onRetry?: () => void }
  | { kind: "fixed"; summary: string };

export type ChatModelPickerProps = {
  /** Whose 「最近使った」 list this is (the signed-in user). */
  scopeKey: string | null;
  providers: PickerCatalogProvider[];
  modelsFor: (providerId: string) => PickerCatalogModel[];
  selection: ChatModelPickerSelection | null;
  /** Saves provider + model (`<model>` or `<model>#paid`); false when it was not applied. May be async: the panel waits for the save before moving to the effort column, and the effort column stays disabled while it runs. */
  onSelect: (provider: string, value: string) => boolean | Promise<boolean>;
  effort: ChatModelPickerEffort;
  /** "error": the list could not be read and nothing is on hand; "loading": the first read is running. */
  status: "ready" | "loading" | "error";
  /** The list could not be refreshed and the last one is shown. */
  stale: boolean;
  onRetry?: () => void;
  /** Where the choice is saved, as one sentence. */
  scopeNote: ReactNode;
  /** Something to show under the strengths (the local model's readiness). */
  statusSlot?: ReactNode;
  /** `auto`: the chip shows ✦ (おまかせ) in place of the provider's mark. */
  chip: { name: string; effort: string | null; paid: boolean; providerId: string; providerLabel: string; title: string; auto?: boolean; who?: { characterName: string | null; characterAvatarUrl?: string | null } };
  /** キャラクター列を足す（無ければモデル設定の3列のまま）。 */
  people?: ChatPickerPeople;
  /** モデル側 3 列の出し方（既定は通常の picker）。 */
  modelRegion?: ChatPickerModelRegion;
  /** 入力欄側だけが付けるチップの class（共通チップに @container 等を直付けしない）。 */
  chipClassName?: string;
  /** 列の下に出す保存失敗などの 1 行（再試行つき）。 */
  panelError?: { message: string; onRetry?: () => void; actionHref?: string; actionLabel?: string } | null;
  /** モデル列の見出しの現在値に出すプール表示（「プール: <pool_id>」）。 */
  poolLabel?: string | null;
  /** The おまかせ row at the top of the panel; omitted where there is no such choice. */
  auto?: ChatModelPickerAuto;
  /** The deployment fixes the model: the chip only shows it. */
  fixed?: boolean;
  /** Saving is not possible right now (the route is loading or a switch is running): rows cannot be picked. */
  selectBlocked?: boolean;
  disabled?: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 閉じたあとにフォーカスを戻す先（チャットの入力欄など）。未指定かつ people なしなら Base UI 既定のトリガーへ戻る。 */
  finalFocus?: ComponentProps<typeof PopoverContent>["finalFocus"];
};

/** The colour of each 課金 mark; also used by the note under a reply that came from the fallback route. */
export const BILLING_TAG_CLASS: Record<string, string> = {
  free: "bg-emerald-500/12 text-emerald-700 dark:text-emerald-300",
  subscription: "bg-violet-500/12 text-violet-700 dark:text-violet-300",
  local: "bg-slate-500/12 text-slate-700 dark:text-slate-300",
  app: "bg-sky-500/12 text-sky-700 dark:text-sky-300",
  paid: "bg-rose-500/12 text-rose-700 dark:text-rose-300",
};

/** 無料枠 / サブスク / ローカル / 従量課金 (a provider that needs the paid permission is 従量課金 too) / アプリ. */
export function billingTag(row: Pick<ModelPickerRow, "display">): { label: string; tone: string } {
  const id = row.display.id;
  if (id === "gated" || id === "paid") return { label: "従量課金", tone: "paid" };
  return { label: row.display.label, tone: id };
}

export function ProviderMark({ id, className }: { id: string; label: string; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("grid size-5 shrink-0 place-items-center rounded-full text-xs font-bold leading-none text-white", className)}
      style={{ backgroundColor: `hsl(${providerHue(id)} 52% 42%)` }}
    >
      <ProviderIcon id={id} />
    </span>
  );
}

/** ✦: おまかせ (the agent's route), in the provider mark's place. */
function AutoMark() {
  return (
    <span aria-hidden="true" className="grid size-5 shrink-0 place-items-center text-sm leading-none text-primary" data-model-picker-auto-mark="true">
      ✦
    </span>
  );
}

function CharacterAvatarMark({
  src,
  initial,
  className,
}: {
  src?: string | null;
  initial: string;
  className?: string;
}) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const normalizedSrc = src?.trim() || null;
  const showImage = Boolean(normalizedSrc) && failedSrc !== normalizedSrc;

  if (showImage && normalizedSrc) {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- authenticated character avatar bytes
      <img
        src={normalizedSrc}
        alt=""
        aria-hidden="true"
        onError={() => setFailedSrc(normalizedSrc)}
        className="size-5 shrink-0 rounded-full object-cover"
      />
    );
  }

  return (
    <span
      aria-hidden="true"
      className={cn(
        "grid size-5 shrink-0 place-items-center rounded-full bg-[#6d4fb3] font-bold leading-none text-white",
        className,
      )}
    >
      {initial}
    </span>
  );
}

const BLOCKED_REASON = "設定を読み込んでいます。少し待ってから選んでください";
const itemSelector = "[data-picker-item]:not([data-picker-hidden])";
const columnItems = (root: HTMLElement | null, column: string) =>
  Array.from(root?.querySelectorAll<HTMLElement>(`[data-picker-col="${column}"] ${itemSelector}`) ?? []);

export function ChatModelPicker(props: ChatModelPickerProps) {
  const { open, onOpenChange, chip, fixed, disabled, people, chipClassName, finalFocus } = props;
  const suppressCloseRef = useRef(false);
  const composingRef = useRef(false);
  const popupRef = useRef<HTMLDivElement>(null);
  const lastCloseReasonRef = useRef<string | null>(null);
  // IME 変換中かどうかは窓全体で見る（変換は検索欄の中で起きる）。
  useEffect(() => {
    if (!open) {
      composingRef.current = false;
      return;
    }
    const start = () => { composingRef.current = true; };
    const end = () => { composingRef.current = false; };
    window.addEventListener("compositionstart", start, true);
    window.addEventListener("compositionend", end, true);
    return () => {
      composingRef.current = false;
      window.removeEventListener("compositionstart", start, true);
      window.removeEventListener("compositionend", end, true);
    };
  }, [open ]);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [scopeOwnerId, setScopeOwnerId] = useState<string | null>(null);
  // The Popover is a portal: stamp the opening composer's scope id on the
  // window so shortcut ownership can attribute focus inside it (§5).
  useEffect(() => {
    if (open) lastCloseReasonRef.current = null;
    if (!open) return;
    setScopeOwnerId(
      triggerRef.current?.closest<HTMLElement>("[data-composer-scope-owner]")
        ?.dataset.composerScopeOwner ?? null,
    );
  }, [open ]);
  const name = chip.name || "モデル未選択";
  const trigger = (
    <Button
      ref={triggerRef}
      type="button"
      variant="ghost"
      className={cn(
        "h-8 min-w-0 justify-start gap-1.5 rounded-lg bg-primary/8 px-2 text-left hover:bg-primary/12",
        chipClassName ?? "max-w-[min(13rem,100%)] shrink",
      )}
      data-testid="chat-model-picker-chip"
      aria-label={`モデルと effort: ${chip.title}`}
      title={chip.title}
      disabled={disabled}
    />
  );
  const chipBody = (
    <>
      {chip.who ? (
        <span className="flex min-w-0 max-w-[45%] shrink items-center gap-1" data-model-picker-chip-who="true">
          <CharacterAvatarMark
            src={chip.who.characterAvatarUrl}
            initial={chip.who.characterName?.trim().charAt(0) || "C"}
            className="text-[10px]"
          />
          <span aria-hidden="true" className="shrink-0 text-muted-foreground">┆</span>
        </span>
      ) : null}
      {chip.auto ? (
        <AutoMark />
      ) : chip.providerId ? (
        <ProviderMark id={chip.providerId} label={chip.providerLabel} />
      ) : null}
      <span className="min-w-0 truncate text-xs font-medium" data-model-picker-chip-name="true">{name}</span>
      {chip.effort ? <span className="shrink-0 text-xs text-muted-foreground" data-model-picker-chip-effort="true">{chip.effort}</span> : null}
      {chip.paid ? <span className={cn("shrink-0 rounded-full px-1.5 text-xs leading-5", BILLING_TAG_CLASS.paid)}>従量課金</span> : null}
    </>
  );
  if (fixed && !people) {
    return (
      <span
        className={cn(
          "flex h-8 min-w-0 items-center gap-1.5 rounded-lg bg-muted px-2",
          chipClassName ?? "max-w-[min(13rem,100%)]",
        )}
        data-testid="chat-model-picker-chip"
        title={chip.title}
      >
        {chipBody}
      </span>
    );
  }
  return (
    <Popover open={open} onOpenChange={(next, details) => {
      if (!next && suppressCloseRef.current) {
        suppressCloseRef.current = false;
        details?.cancel?.();
        return;
      }
      // IME 変換中の Esc は変換を取り消すためのもので、窓は閉じない。
      if (!next && details?.reason === "escape-key" && composingRef.current) { details.cancel(); return; }
      if (!next) {
        lastCloseReasonRef.current = details?.reason ?? null;
        // Esc で閉じたときは閉じる動きを待たず、すぐ入力欄へ戻す（finalFocus は閉じる動きの後で遅い）。
        if (details?.reason === "escape-key" && typeof finalFocus === "function") {
          const target = finalFocus("keyboard");
          if (target instanceof HTMLElement) requestAnimationFrame(() => target.focus());
        }
      }
      onOpenChange(next);
    }}>
      <PopoverTrigger render={trigger}>{chipBody}</PopoverTrigger>
      <PopoverContent
        ref={popupRef}
        side="top"
        align="end"
        sideOffset={8}
        collisionPadding={8}
        className={cn("gap-0 overflow-hidden p-0", people?.character ? "w-[min(52rem,calc(100vw-1rem))]" : "w-[min(48rem,calc(100vw-1rem))]")}
        initialFocus={false}
        // チャットの統合の窓（people あり）は閉じる遷移が終わったあと Base UI の finalFocus で入力欄へ戻す。
        // agent-graph などの単独の窓（people なし、finalFocus 未指定）は、従来どおりトリガーへ戻す。
        finalFocus={
          finalFocus !== undefined
            ? (closeType) => {
                const reason = lastCloseReasonRef.current;
                lastCloseReasonRef.current = null;
                if (reason === "outside-press") {
                  const active = document.activeElement;
                  if (
                    active &&
                    active !== document.body &&
                    !popupRef.current?.contains(active)
                  ) {
                    return false;
                  }
                }
                if (typeof finalFocus === "function") return finalFocus(closeType);
                if (typeof finalFocus === "object" && finalFocus !== null) return finalFocus.current;
                return finalFocus;
              }
            : people
              ? false
              : undefined
        }
        data-composer-scope-owner={scopeOwnerId ?? undefined}
      >
        {open ? (
          <ChatModelPickerPanel
            {...props}
            onSuppressClose={() => {
              suppressCloseRef.current = true;
              queueMicrotask(() => { suppressCloseRef.current = false; });
            }}
          />
        ) : null}
      </PopoverContent>
    </Popover>
  );
}

export type PickerColumn = "character" | "provider" | "model" | "effort";

const COLUMN_TITLES: Record<PickerColumn, string> = {
  character: "キャラクター",
  provider: "提供元",
  model: "モデル",
  effort: "effort",
};

function ColumnHeader({ title, current, active }: { title: string; current?: string | null; active: boolean }) {
  return (
    <div
      data-picker-heading="true"
      data-active={active ? "true" : undefined}
      className={cn("shrink-0 border-t-2 px-2 pt-1.5 pb-1", active ? "border-primary" : "border-transparent")}
    >
      <div className={cn("text-[11px] font-medium", active ? "text-primary" : "text-muted-foreground")}>{title}</div>
      <div className="truncate text-xs font-bold" title={current ?? undefined}>{current ?? " "}</div>
    </div>
  );
}

export function ChatModelPickerPanel(props: ChatModelPickerProps & { onSuppressClose?: () => void }) {
  const {
    scopeKey,
    providers,
    modelsFor,
    selection,
    onSelect,
    effort,
    status,
    stale,
    onRetry,
    scopeNote,
    statusSlot,
    selectBlocked = false,
    auto,
    onOpenChange,
    people,
    panelError,
    onSuppressClose,
  } = props;
  const modelRegion: ChatPickerModelRegion = props.modelRegion ?? { kind: "picker" };
  const { permissions, loading: permissionsLoading } = useProviderBilling(true);
  const billingContext = useFreeTeamBillingContext(true);
  const openAiFree = useOpenAiFreeModels(true);
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const [recent, setRecent] = useState<RecentRoute[]>(() => readRecentRoutes(scopeKey));
  const [query, setQuery] = useState("");
  const [activeColumn, setActiveColumn] = useState<PickerColumn>("model");
  const [blocked, setBlocked] = useState<{ column: PickerColumn; message: string } | null>(null);
  const [savingModel, setSavingModel] = useState(false);

  const rowsByProvider = useMemo(() => {
    const map = new Map<string, ModelPickerRow[]>();
    for (const provider of providers) {
      map.set(provider.id.trim().toLowerCase(), providerRows(provider, modelsFor(provider.id), { permissions, context: billingContext, providers }));
    }
    return map;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [billingContext, modelsFor, permissions, providers, openAiFree.models]);
  const rowsOf = useCallback((id: string) => rowsByProvider.get(id.trim().toLowerCase()) ?? [], [rowsByProvider]);
  const providerEntries = useMemo(() => pickerProviders(providers, (provider) => rowsOf(provider.id)), [providers, rowsOf]);
  const recentList = useMemo(() => recentRows(recent, rowsOf), [recent, rowsOf]);
  const selectedProviderId = selection?.provider?.trim().toLowerCase() ?? "";
  const [chosenView, setView] = useState<string | null>(null);
  const view =
    chosenView ??
    providerEntries.find((entry) => entry.id.trim().toLowerCase() === selectedProviderId)?.id ??
    providerEntries.find((entry) => entry.usable)?.id ??
    providerEntries[0]?.id ??
    RECENT_VIEW;

  const searching = query.trim() !== "";
  const listRows = useMemo(() => {
    if (searching) return searchRows([...rowsByProvider.values()].flat(), query);
    if (view === RECENT_VIEW) return recentList;
    return rowsOf(view);
  }, [query, recentList, rowsByProvider, rowsOf, searching, view]);
  const numbered = useMemo(() => shortcutRows(listRows), [listRows]);
  const showProviderInRow = searching || view === RECENT_VIEW;
  const isSelected = (row: ModelPickerRow) =>
    !auto?.active &&
    Boolean(selection) &&
    row.provider.trim().toLowerCase() === selectedProviderId &&
    row.model === selection?.model &&
    (row.billing ?? null) === (selection?.billing === "paid" ? "paid" : null);

  const effortEmpty = effort.unsupported || (!effort.pending && effort.options.length === 0);
  const hasPeople = Boolean(people?.character);
  const modelRegionPicker = modelRegion.kind === "picker";
  const columnOrder = useMemo<PickerColumn[]>(() => {
    const order: PickerColumn[] = [];
    if (people?.character) order.push("character");
    if (modelRegionPicker) order.push("provider", "model", "effort");
    return order;
  }, [people, modelRegionPicker]);

  const isColumnEmpty = useCallback((column: PickerColumn): boolean => {
    if (column === "effort") return effortEmpty;
    if (column === "character") return (people?.character?.options.length ?? 0) === 0;
    return false; // provider / model always have a search box or rows to land on
  }, [effortEmpty, people]);

  const focusColumn = useCallback((column: PickerColumn, preferSelected = true) => {
    const items = columnItems(rootRef.current, column);
    let target: HTMLElement | undefined;
    if (column === "provider") {
      target =
        items.find((item) => item.getAttribute("aria-current") === "true") ??
        items.find((item) => item.getAttribute("aria-selected") === "true") ??
        items.find((item) => item.getAttribute("aria-disabled") !== "true") ??
        items[0];
    } else {
      target =
        (preferSelected ? items.find((item) => item.getAttribute("aria-selected") === "true" && item.getAttribute("aria-disabled") !== "true") : undefined) ??
        items.find((item) => item.getAttribute("aria-disabled") !== "true") ??
        items[0];
    }
    if (!target) {
      // No rows (e.g. a search with no matches): the column's search box
      // is still a valid landing spot.
      const search = rootRef.current?.querySelector<HTMLElement>(
        `[data-picker-col="${column}"] [data-picker-search]`,
      );
      if (!search) return false;
      search.focus({ preventScroll: true });
      return true;
    }
    target.focus({ preventScroll: true });
    target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    return true;
  }, []);

  const moveColumn = useCallback((from: PickerColumn, direction: 1 | -1) => {
    const index = columnOrder.indexOf(from);
    for (let i = index + direction; i >= 0 && i < columnOrder.length; i += direction) {
      const next = columnOrder[i];
      if (isColumnEmpty(next)) continue;
      if (focusColumn(next)) return true;
    }
    // No column that way: a retry button (status region / panel error) is
    // the only other keyboard-reachable control.
    if (direction === 1) {
      const retry = rootRef.current?.querySelector<HTMLElement>("[data-picker-retry]");
      if (retry) { retry.focus(); return true; }
    }
    return false;
  }, [columnOrder, focusColumn, isColumnEmpty]);

  const initialFocusDone = useRef(false);
  const permissionsLoadingRef = useRef(permissionsLoading);
  useEffect(() => {
    permissionsLoadingRef.current = permissionsLoading;
  }, [permissionsLoading]);
  const setRoot = useCallback((node: HTMLDivElement | null) => {
    rootRef.current = node;
    if (node && !initialFocusDone.current) {
      initialFocusDone.current = true;
      let frames = 0;
      const attempt = () => {
        frames += 1;
        // Popover の配置と課金権限の取得が済むまで待ってから、見える位置へ
        // スクロールできる行に最初のフォーカスを当てる。
        if (permissionsLoadingRef.current && frames < 60) {
          requestAnimationFrame(attempt);
          return;
        }
        requestAnimationFrame(() => {
          // First focus: the model column's selected (or first selectable)
          // row; then provider → character.
          for (const column of ["model", "provider", "character"] as PickerColumn[]) {
            if (!columnOrder.includes(column) && column !== "provider") continue;
            if (column === "provider" && !modelRegionPicker) continue;
            if (isColumnEmpty(column)) continue;
            if (focusColumn(column)) return;
          }
          node.focus({ preventScroll: true });
        });
      };
      requestAnimationFrame(attempt);
    }
  }, [columnOrder, focusColumn, isColumnEmpty, modelRegionPicker]);

  const pick = useCallback(async (row: ModelPickerRow) => {
    if (row.disabled || selectBlocked || savingModel) {
      if (row.disabled && row.reason) setBlocked({ column: "model", message: row.reason });
      return;
    }
    setBlocked(null);
    // A synchronous save applies at once; only a Promise save locks the
    // effort column while it runs (the Agent route's immediate save).
    const result = onSelect(row.provider, row.value);
    let applied = false;
    if (result instanceof Promise) {
      setSavingModel(true);
      try {
        applied = await result;
      } finally {
        setSavingModel(false);
      }
    } else {
      applied = result;
    }
    if (!applied) return;
    setRecent(recordRecentRoute(scopeKey, { provider: row.provider, model: row.model, ...(row.billing === "paid" ? { billing: "paid" as const } : {}) }));
    setQuery("");
    setView(row.provider);
    requestAnimationFrame(() => {
      if (!focusColumn("effort")) onOpenChange(false);
    });
  }, [focusColumn, onOpenChange, onSelect, scopeKey, savingModel, selectBlocked]);

  const effortDisabledEffective = effort.disabled || savingModel;
  const pickEffort = useCallback((value: string) => {
    if (effortDisabledEffective) return;
    if (value !== effort.value) effort.onChange(value);
    onOpenChange(false);
  }, [effort, effortDisabledEffective, onOpenChange]);

  const pickCharacter = useCallback((id: string) => {
    if (!people?.character) return;
    if (people.character.columnDisabledReason) { setBlocked({ column: "character", message: people.character.columnDisabledReason }); return; }
    setBlocked(null);
    people.character.onPick(id);
    requestAnimationFrame(() => {
      // Character Enter goes straight to the model column (the provider
      // in between is already decided by the current route).
      if (!focusColumn("model")) moveColumn("character", 1);
    });
  }, [focusColumn, moveColumn, people]);

  const pickAuto = useCallback(() => {
    if (!auto) return;
    if (!auto.active) {
      if (selectBlocked) return;
      auto.onPick();
    }
    onOpenChange(false);
  }, [auto, onOpenChange, selectBlocked]);

  const onKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    // IME composition keys belong to the IME, never to the panel.
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.ctrlKey || event.altKey || event.metaKey) return;
    const target = event.target as HTMLElement;
    const searchColumn = target.dataset?.pickerSearch as PickerColumn | undefined;
    const column = (searchColumn ?? target.closest<HTMLElement>("[data-picker-col]")?.dataset.pickerCol) as PickerColumn | undefined;

    if (searchColumn) {
      if (event.key === "Tab") {
        event.preventDefault();
        moveColumn(searchColumn, event.shiftKey ? -1 : 1);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        focusColumn(searchColumn, false);
      } else if (event.key === "Enter") {
        event.preventDefault();
        const first = numbered[0];
        if (first) void pick(first);
      } else if (event.key === "Escape") {
        if (query) {
          // Clear the text only; the Popover must not close.
          event.preventDefault();
          event.stopPropagation();
          onSuppressClose?.();
          setQuery("");
        } else {
          event.preventDefault();
          onOpenChange(false);
        }
      }
      return;
    }

    if (!column) {
      if (event.key === "Escape") {
        event.preventDefault();
        onOpenChange(false);
        return;
      }
      if (event.key === "Tab") {
        // From a retry button, Tab goes back into the columns.
        event.preventDefault();
        const first = columnOrder.find((col) => !isColumnEmpty(col));
        if (first) focusColumn(first);
      }
      return;
    }

    if (event.key === "Tab") {
      event.preventDefault();
      moveColumn(column, event.shiftKey ? -1 : 1);
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      onOpenChange(false);
      return;
    }
    if (event.key === "Enter" && column === "provider" && !target.closest("[data-testid='chat-model-picker-auto']")) {
      // The provider choice itself was applied on focus; Enter only
      // advances to the models of that provider.
      event.preventDefault();
      focusColumn("model");
      return;
    }
    if (/^[1-9]$/.test(event.key) && (column === "model" || column === "provider")) {
      const row = numbered[Number(event.key) - 1];
      if (row) { event.preventDefault(); void pick(row); }
      return;
    }
    const items = columnItems(rootRef.current, column);
    const index = items.indexOf(target.closest<HTMLElement>("[data-picker-item]") ?? target);
    const move = (next: number) => {
      const item = items[Math.max(0, Math.min(items.length - 1, next))];
      if (item) { item.focus(); item.scrollIntoView?.({ block: "nearest", inline: "nearest" }); }
    };
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        move(index + 1);
        return;
      case "ArrowUp":
        event.preventDefault();
        if (column === "model" && index <= 0) {
          searchRef.current?.focus();
        } else move(index - 1);
        return;
      case "Home": event.preventDefault(); move(0); return;
      case "End": event.preventDefault(); move(items.length - 1); return;
      case "ArrowRight":
        event.preventDefault();
        moveColumn(column, 1);
        return;
      case "ArrowLeft":
        event.preventDefault();
        moveColumn(column, -1);
        return;
      default:
        break;
    }
    if (event.key.length === 1 && event.key.trim() !== "") {
      if (column === "model") {
        // Typing starts a model search.
        event.preventDefault();
        setQuery((current) => current + event.key);
        searchRef.current?.focus();
      } else {
        // Type-ahead: focus the first row whose label starts with the key.
        const key = event.key.toLowerCase();
        const match = items.find((item) => (item.textContent ?? "").trim().toLowerCase().startsWith(key));
        if (match) { event.preventDefault(); match.focus(); match.scrollIntoView?.({ block: "nearest", inline: "nearest" }); }
      }
    }
  }, [columnOrder, focusColumn, isColumnEmpty, moveColumn, numbered, onOpenChange, onSuppressClose, pick, query]);

  const disabledRows = listRows.filter((row) => row.disabled);
  const enabledRows = listRows.filter((row) => !row.disabled);
  const disabledReasons = [...new Set(disabledRows.map((row) => row.reason).filter(Boolean))] as string[];
  const permissionProvider = !searching && view !== RECENT_VIEW && hasRouteBilling(view) && permissions && !permissionsLoading && !paidPermitted(view, permissions) && disabledRows.some((row) => row.billing === "paid" || row.provider === "openrouter")
    ? view.toLowerCase()
    : null;
  const viewEntry = providerEntries.find((entry) => entry.id === view);
  const openAiFreeUnknown = !searching && view.trim().toLowerCase() === "openai" && openAiFree.status !== "ready";
  const selectedName = (() => {
    if (!selection) return "";
    const row = rowsOf(selection.provider).find((item) => item.model === selection.model);
    return row?.name ?? selection.model;
  })();
  const selectedProviderLabel = providerEntries.find((entry) => entry.id.trim().toLowerCase() === selectedProviderId)?.label ?? selection?.provider ?? "";
  const currentEffortLabel = effort.options.find((option) => option.value === effort.value)?.label ?? effort.value;

  if (!hasPeople && modelRegionPicker && status !== "ready" && providers.length === 0) {
    return (
      <div ref={setRoot} data-testid="chat-model-picker-panel" className="grid place-items-center gap-3 px-6 py-10 text-center text-sm">
        <p className="text-muted-foreground" role={status === "error" ? "alert" : "status"}>
          {status === "loading" ? "モデルの一覧を読み込んでいます…" : "モデルの一覧を読み込めませんでした。少し待ってから読み込み直してください。"}
        </p>
        {status === "error" && onRetry ? (
          <Button type="button" variant="outline" size="sm" onClick={onRetry} data-picker-item="" data-picker-retry="">
            <RotateCw className="size-4" aria-hidden="true" /> 再読み込み
          </Button>
        ) : null}
      </div>
    );
  }

  const renderRow = (row: ModelPickerRow) => {
    const selected = isSelected(row);
    const number = numbered.indexOf(row);
    const tag = billingTag(row);
    return (
      <button
        key={row.key}
        type="button"
        role="option"
        data-picker-item=""
        data-picker-row={row.key}
        aria-selected={selected}
        aria-disabled={row.disabled || selectBlocked || savingModel || undefined}
        tabIndex={selected || (!numbered.some(isSelected) && number === 0) ? 0 : -1}
        title={row.reason ?? (selectBlocked ? BLOCKED_REASON : undefined)}
        onClick={() => void pick(row)}
        className={cn(
          "flex min-h-9 w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-none",
          "hover:bg-muted focus-visible:bg-surface-slate focus-visible:ring-2 focus-visible:ring-primary",
          row.disabled && "cursor-not-allowed text-muted-foreground",
          selected && "font-semibold",
        )}
      >
        {showProviderInRow ? <ProviderMark id={row.provider} label={row.providerLabel} /> : null}
        <span className="min-w-0 flex-1">
          <span className={cn("block truncate", selected && "font-semibold", row.disabled && "opacity-80")}>{row.name}</span>
          {showProviderInRow ? <span className="block truncate text-xs text-muted-foreground">{row.providerLabel}</span> : null}
          {row.disabled && disabledReasons.length > 1 && row.reason ? <span className="block truncate text-xs text-muted-foreground">{row.reason}</span> : null}
          {row.disabled && row.reason ? <span className="sr-only">{`（選べません: ${row.reason}）`}</span> : null}
        </span>
        <span className={cn("shrink-0 rounded-full px-1.5 text-xs leading-5", BILLING_TAG_CLASS[tag.tone] ?? BILLING_TAG_CLASS.local)}>{tag.label}</span>
        <span className="grid w-4 shrink-0 place-items-center text-primary">{selected ? <Check className="size-4" aria-label="選択中" /> : null}</span>
        <kbd className={cn("min-w-5 shrink-0 rounded bg-muted px-1 text-center font-sans text-xs text-muted-foreground", number < 0 && "invisible")} aria-hidden="true">{number >= 0 ? number + 1 : "0"}</kbd>
      </button>
    );
  };

  const blockedNote = (column: PickerColumn) =>
    blocked?.column === column ? (
      <p role="status" className="px-2 py-1 text-xs text-destructive">{`選べません: ${blocked.message}`}</p>
    ) : null;

  const characterCurrent = people?.character?.options.find((option) => option.id === people.character?.value)?.label ?? "";

  const hint = (() => {
    switch (activeColumn) {
      case "character":
        return modelRegionPicker
          ? "↑↓ 移動・Enter 決定してモデルへ・←→ 列・Esc 閉じる"
          : "↑↓ 移動・Enter 決定・←→ 列・Esc 閉じる";
      case "provider":
        return "↑↓ 提供元を切替・Enter モデルへ・1〜9 で選ぶ・←→ 列・Esc 閉じる";
      case "model":
        return effortEmpty
          ? "↑↓ 移動・Enter 決定して閉じる・1〜9 で選ぶ・←→ 列・Esc 閉じる"
          : "↑↓ 移動・Enter 決定して effort へ・1〜9 で選ぶ・←→ 列・Esc 閉じる";
      case "effort":
        return "↑↓ 移動・Enter 決定して閉じる・←→ 列・Esc 閉じる";
    }
  })();

  return (
    <div
      ref={setRoot}
      tabIndex={-1}
      data-testid="chat-model-picker-panel"
      className="flex max-h-[min(80vh,36rem)] flex-col text-sm"
      onKeyDown={onKeyDown}
      onFocusCapture={(event) => {
        const col = (event.target as HTMLElement).closest<HTMLElement>("[data-picker-col]")?.dataset.pickerCol as PickerColumn | undefined;
        if (col) setActiveColumn(col);
      }}
    >
      {hasPeople ? (
        <div className="flex shrink-0 border-b text-[11px] font-medium text-muted-foreground" aria-hidden="true">
          <span className="min-w-0 flex-1 px-3 py-1.5 sm:w-40 sm:flex-none sm:border-r-[3px] sm:border-double sm:border-border">キャラクター</span>
          <span className="min-w-0 flex-1 px-3 py-1.5">どのモデルで・どれだけ考えるか</span>
        </div>
      ) : null}
      <div className={cn("flex min-h-0 flex-1 flex-col overflow-y-auto sm:overflow-hidden", hasPeople ? "sm:flex-row sm:overflow-x-auto" : "sm:grid sm:grid-cols-[11rem_minmax(0,1fr)_13rem]")}>
        {people?.character ? (
          <div
            role="listbox"
            aria-label="キャラクター"
            aria-orientation="vertical"
            data-picker-col="character"
            className="flex shrink-0 flex-col border-b p-1 sm:h-[min(26rem,60vh)] sm:w-40 sm:overflow-y-auto sm:border-r-[3px] sm:border-double sm:border-border sm:border-b-0"
          >
            <ColumnHeader title={COLUMN_TITLES.character} current={characterCurrent} active={activeColumn === "character"} />
            {people.character.status === "loading" ? (
              <p className="px-2 py-2 text-xs text-muted-foreground" role="status">キャラクターを読み込んでいます…</p>
            ) : people.character.options.map((option) => {
              const selected = option.id === people.character?.value;
              const disabled = Boolean(people.character?.columnDisabledReason);
              const initial = option.label.trim().charAt(0) || "C";
              return (
                <button
                  key={option.id}
                  type="button"
                  role="option"
                  data-picker-item=""
                  aria-selected={selected}
                  aria-disabled={disabled || undefined}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => pickCharacter(option.id)}
                  className={cn(
                    "flex min-h-9 w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-none hover:bg-muted focus-visible:bg-surface-slate focus-visible:ring-2 focus-visible:ring-primary",
                    selected && "font-semibold",
                    disabled && "cursor-not-allowed text-muted-foreground",
                  )}
                >
                  <CharacterAvatarMark
                    src={option.avatarUrl}
                    initial={initial}
                    className="text-[11px]"
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{option.label}</span>
                    {option.sub ? <span className="block truncate text-xs text-muted-foreground">{option.sub}</span> : null}
                  </span>
                  <span className="grid w-4 shrink-0 place-items-center text-primary">{selected ? <Check className="size-4" aria-label="選択中" /> : null}</span>
                </button>
              );
            })}
            {people.character.status === "error" && people.character.onRetry ? (
              <button type="button" data-picker-retry="" className="mx-2 mt-1 text-left text-xs text-primary underline-offset-2 hover:underline" onClick={people.character.onRetry}>再試行</button>
            ) : null}
            {blockedNote("character")}
          </div>
        ) : null}

        {modelRegion.kind === "status" ? (
          <div className="grid flex-1 place-items-center gap-3 px-6 py-10 text-center" data-picker-col-status="true">
            <p className="text-muted-foreground" role={modelRegion.tone === "error" ? "alert" : "status"}>{modelRegion.message}</p>
            {modelRegion.onRetry ? (
              <Button type="button" variant="outline" size="sm" onClick={modelRegion.onRetry} data-picker-retry="">
                <RotateCw className="size-4" aria-hidden="true" /> 再読み込み
              </Button>
            ) : null}
          </div>
        ) : modelRegion.kind === "fixed" ? (
          <div className="grid flex-1 place-items-center px-6 py-10 text-center" data-picker-col-status="true">
            <p className="rounded-md border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">{modelRegion.summary}</p>
          </div>
        ) : (
          <>
            {/* 提供元 */}
            <div
              role="listbox"
              aria-label="提供元"
              aria-orientation="vertical"
              data-picker-col="provider"
              className="flex shrink-0 gap-1.5 overflow-x-auto border-b p-2 sm:h-[min(26rem,60vh)] sm:w-[10.5rem] sm:flex-col sm:gap-0.5 sm:overflow-y-auto sm:overflow-x-hidden sm:border-r sm:border-b-0"
            >
              <ColumnHeader
                title={COLUMN_TITLES.provider}
                current={
                  auto?.active
                    ? auto.label.startsWith("おまかせ")
                      ? "✦ おまかせ"
                      : selectedProviderLabel || "全体の決まり"
                    : selectedProviderLabel
                }
                active={activeColumn === "provider"}
              />
              {auto ? (
                <button
                  type="button"
                  role="option"
                  data-picker-item=""
                  data-testid="chat-model-picker-auto"
                  aria-selected={auto.active}
                  aria-disabled={(!auto.active && selectBlocked) || undefined}
                  tabIndex={auto.active ? 0 : -1}
                  title={auto.title ?? (selectBlocked ? BLOCKED_REASON : undefined)}
                  onClick={pickAuto}
                  className={cn(
                    "flex min-h-9 w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-none hover:bg-muted focus-visible:bg-surface-slate focus-visible:ring-2 focus-visible:ring-primary",
                    auto.active && "bg-primary/8 font-semibold",
                  )}
                >
                  <AutoMark />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate leading-5">{auto.label}</span>
                    {auto.sub ? <span className="block truncate text-xs text-muted-foreground">{auto.sub}</span> : null}
                  </span>
                  <span className="grid w-4 shrink-0 place-items-center text-primary">{auto.active ? <Check className="size-4" aria-label="選択中" /> : null}</span>
                </button>
              ) : null}
              <ProviderButton id={RECENT_VIEW} label="最近使った" current={!searching && view === RECENT_VIEW} selected={false} onPick={setView} icon={<History className="size-4" aria-hidden="true" />} />
              <div className="mx-1 my-1 hidden h-px bg-border sm:block" aria-hidden="true" />
              {providerEntries.map((entry, index) => (
                <div key={entry.id} className="contents">
                  {!entry.usable && (index === 0 || providerEntries[index - 1]?.usable) ? (
                    <div className="hidden px-2 pt-2 pb-0.5 text-xs text-muted-foreground sm:block" aria-hidden="true">使えない</div>
                  ) : null}
                  <ProviderButton
                    id={entry.id}
                    label={entry.label}
                    current={!searching && view === entry.id}
                    selected={!auto?.active && entry.id.trim().toLowerCase() === selectedProviderId}
                    usable={entry.usable}
                    reason={entry.reason}
                    onPick={setView}
                  />
                </div>
              ))}
              {blockedNote("provider")}
            </div>

            {/* モデル */}
            <div className={cn("flex min-w-0 flex-1 flex-col sm:h-[min(26rem,60vh)] sm:border-r", hasPeople && "sm:min-w-[14rem]")} data-picker-col="model">
              <ColumnHeader title={COLUMN_TITLES.model} current={props.poolLabel ?? selectedName} active={activeColumn === "model"} />
              <label className="mx-2 mt-1 mb-1 flex h-9 shrink-0 items-center gap-2 rounded-md border px-2 focus-within:ring-2 focus-within:ring-primary">
                <Search className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <input
                  ref={searchRef}
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="モデルを検索"
                  aria-label="モデルを検索"
                  data-picker-search="model"
                  className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
                />
              </label>
              <div
                role="listbox"
                aria-label={searching ? "検索したモデル" : view === RECENT_VIEW ? "最近使ったモデル" : `${viewEntry?.label ?? ""}のモデル`}
                className="max-h-60 min-h-0 flex-1 overflow-y-auto px-1.5 pb-1.5 sm:max-h-none"
              >
                {openAiFreeUnknown ? (
                  <p className="px-2 pt-1 pb-2 text-xs text-muted-foreground" role="status" data-testid="chat-model-picker-openai-free-unknown">
                    {openAiFree.status === "error" ? `${OPENAI_FREE_UNKNOWN_REASON}。従量課金の行だけを出しています` : "無料枠の対象を確認しています…"}
                  </p>
                ) : null}
                {listRows.length === 0 ? (
                  <p className="px-2 py-6 text-center text-xs text-muted-foreground" role="status">
                    {searching ? "一致するモデルはありません" : view === RECENT_VIEW ? "まだありません。モデルを選ぶとここに並びます（8 件まで）" : viewEntry?.reason ?? "使えるモデルがありません"}
                  </p>
                ) : null}
                {enabledRows.map(renderRow)}
                {disabledRows.length ? (
                  <div className="flex items-baseline gap-2 px-2 pt-3 pb-1 text-xs text-muted-foreground" data-picker-disabled-heading="true">
                    <span className="min-w-0 flex-1">{disabledReasons.length === 1 ? `選べません ・ ${disabledReasons[0]}` : "選べません"}</span>
                    {permissionProvider ? (
                      <Link href={billingPermissionHref(permissionProvider)} className="shrink-0 text-primary underline-offset-2 hover:underline" tabIndex={-1}>
                        許可する →
                      </Link>
                    ) : null}
                  </div>
                ) : null}
                {disabledRows.map(renderRow)}
                {blockedNote("model")}
              </div>
            </div>

            {/* effort */}
            <div className="flex min-w-0 shrink-0 flex-col border-t p-2 sm:h-[min(26rem,60vh)] sm:w-[9.5rem] sm:border-t-0" aria-busy={savingModel || undefined}>
              <ColumnHeader title={COLUMN_TITLES.effort} current={savingModel ? "保存中…" : currentEffortLabel} active={activeColumn === "effort"} />
              <div role="listbox" aria-label="effort" data-picker-col="effort" className="min-h-0 flex-1 overflow-y-auto pt-1">
                {effort.unsupported || (!effort.pending && effort.options.length === 0) ? (
                  <p className="px-2 py-2 text-xs text-muted-foreground" data-testid="chat-effort-unsupported">このモデルは effort を選べません</p>
                ) : effort.options.length === 0 ? (
                  <p className="px-2 py-2 text-xs text-muted-foreground" role="status">effort を読み込んでいます…</p>
                ) : (
                  effort.options.map((option) => {
                    const selected = option.value === effort.value;
                    return (
                      <button
                        key={option.value}
                        type="button"
                        role="option"
                        data-picker-item=""
                        aria-selected={selected}
                        aria-disabled={effortDisabledEffective || undefined}
                        tabIndex={selected ? 0 : -1}
                        onClick={() => pickEffort(option.value)}
                        className={cn(
                          "flex min-h-9 w-full items-center justify-between gap-2 rounded-md px-2 text-left text-sm outline-none hover:bg-muted focus-visible:bg-surface-slate focus-visible:ring-2 focus-visible:ring-primary",
                          selected && "font-semibold",
                          effortDisabledEffective && "cursor-not-allowed text-muted-foreground",
                        )}
                      >
                        <span>{option.label}</span>
                        {selected ? <Check className="size-4 text-primary" aria-label="選択中" /> : null}
                      </button>
                    );
                  })
                )}
                {!effort.unsupported && effort.options.find((option) => option.value === effort.value)?.description ? (
                  <p className="px-2 pt-2 text-xs text-muted-foreground" data-testid="chat-effort-description">
                    {effort.options.find((option) => option.value === effort.value)?.description}
                  </p>
                ) : null}
                {statusSlot}
              </div>
              {blockedNote("effort")}
            </div>
          </>
        )}
      </div>

      {panelError ? (
        <div role="alert" className="flex shrink-0 items-center gap-2 border-t px-3 py-2 text-xs text-destructive">
          <span className="min-w-0 flex-1">{panelError.message}</span>
          {panelError.actionHref ? (
            <Link href={panelError.actionHref} className="shrink-0 text-primary underline-offset-2 hover:underline" tabIndex={-1}>{panelError.actionLabel ?? "許可する →"}</Link>
          ) : null}
          {panelError.onRetry ? (
            <button type="button" data-picker-retry="" className="shrink-0 text-primary underline-offset-2 hover:underline" onClick={panelError.onRetry}>再試行</button>
          ) : null}
        </div>
      ) : null}

      <div className="flex shrink-0 flex-col items-stretch gap-x-3 gap-y-1 border-t px-3 py-2 text-xs text-muted-foreground sm:flex-row sm:flex-wrap sm:items-center">
        <span className="min-w-0 flex-1 sm:truncate" data-testid="chat-model-picker-scope">{scopeNote}</span>
        {stale ? (
          <span className="flex shrink-0 items-center gap-1" role="status">
            一覧を更新できませんでした（前回の一覧）
            {onRetry ? <button type="button" data-picker-retry="" className="text-primary underline-offset-2 hover:underline" onClick={onRetry}>再読み込み</button> : null}
          </span>
        ) : null}
        {stale ? null : <span className="hidden shrink-0 sm:inline">{hint}</span>}
      </div>
    </div>
  );
}

function ProviderButton({
  id,
  label,
  current,
  selected,
  usable = true,
  reason,
  icon,
  onPick,
}: {
  id: string;
  label: string;
  /** The provider whose models are listed now (aria-current). */
  current: boolean;
  /** The saved selection (aria-selected). */
  selected: boolean;
  usable?: boolean;
  reason?: string | null;
  icon?: ReactNode;
  onPick: (id: string) => void;
}) {
  return (
    <button
      type="button"
      role="option"
      data-picker-item=""
      data-picker-provider={id}
      aria-selected={selected}
      aria-current={current || undefined}
      tabIndex={current ? 0 : -1}
      title={reason ? `${label}: ${reason}` : label}
      onClick={() => onPick(id)}
      onFocus={() => onPick(id)}
      className={cn(
        "relative flex h-9 shrink-0 items-center gap-2 rounded-md border px-2 text-left text-xs outline-none sm:w-full sm:border-transparent",
        "hover:bg-muted focus-visible:bg-surface-slate focus-visible:ring-2 focus-visible:ring-primary",
        current && "bg-muted font-semibold after:absolute after:inset-x-2 after:bottom-0.5 after:h-0.5 after:rounded-full after:bg-primary sm:after:inset-x-auto sm:after:inset-y-2 sm:after:right-0.5 sm:after:h-auto sm:after:w-0.5",
        !usable && "text-muted-foreground",
      )}
    >
      {icon ?? <ProviderMark id={id} label={label} className={cn(!usable && "opacity-50")} />}
      <span className="min-w-0 truncate">{label}</span>
      {reason ? <span className="sr-only">{`（${reason}）`}</span> : null}
    </button>
  );
}

