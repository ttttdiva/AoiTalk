"use client";

import * as React from "react";
import type { SelectRootChangeEventDetails } from "@base-ui/react/select";

import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

type SelectOption = {
  value: string;
  label: React.ReactNode;
  disabled: boolean;
};

const EMPTY_VALUE = "__aoitalk_app_select_empty_value__";

export type AppSelectChangeEvent = {
  currentTarget: { value: string };
  target: { value: string };
};

export type AppSelectOpenChangeDetails = SelectRootChangeEventDetails;

type TriggerProps = Omit<
  React.ButtonHTMLAttributes<HTMLButtonElement>,
  "children" | "defaultValue" | "name" | "onChange" | "required" | "type" | "value"
>;

export type AppSelectProps = TriggerProps & {
  autoComplete?: string;
  children?: React.ReactNode;
  contentClassName?: string;
  /** Optional trigger-only content; popup options keep their full labels. */
  triggerContent?: React.ReactNode;
  /**
   * Capture-phase keyboard hook for the Base UI popup. This is intentionally
   * opt-in so existing AppSelect consumers keep the native Select behavior.
   */
  onContentKeyDownCapture?: React.KeyboardEventHandler<HTMLDivElement>;
  defaultValue?: number | string | null;
  alignItemWithTrigger?: boolean;
  name?: string;
  onChange?: (event: AppSelectChangeEvent) => void;
  onOpenChange?: (
    open: boolean,
    details?: AppSelectOpenChangeDetails,
  ) => void;
  onOpenChangeComplete?: (open: boolean) => void;
  onValueChange?: (value: string) => void;
  open?: boolean;
  placeholder?: React.ReactNode;
  positionerClassName?: string;
  readOnly?: boolean;
  required?: boolean;
  showSelectedIndicator?: boolean;
  size?: "default" | "sm";
  value?: number | string | null;
  /** Optional portal container. Defaults to document.body. */
  container?: React.RefObject<HTMLElement | null> | HTMLElement | null;
};

function optionValue(value: unknown, label: React.ReactNode) {
  if (value !== undefined && value !== null) return String(value);
  if (typeof label === "string" || typeof label === "number") return String(label);
  return "";
}

type SelectEntry = SelectOption | { group: string; options: SelectOption[] };

function collectEntries(children: React.ReactNode): SelectEntry[] {
  const entries: SelectEntry[] = [];
  const visit = (nodes: React.ReactNode, target: SelectEntry[] = entries) => {
    React.Children.forEach(nodes, (child) => {
      if (!React.isValidElement(child)) return;
      if (child.type === React.Fragment) {
        visit((child.props as { children?: React.ReactNode }).children, target);
      } else if (child.type === "optgroup") {
        const props = child.props as React.OptgroupHTMLAttributes<HTMLOptGroupElement>;
        const options: SelectEntry[] = [];
        visit(props.children, options);
        target.push({ group: props.label ?? "", options: options.filter((item): item is SelectOption => "value" in item).map(item => ({ ...item, disabled: item.disabled || props.disabled === true })) });
      } else if (child.type === "option") {
        const props = child.props as React.OptionHTMLAttributes<HTMLOptionElement>;
        target.push({ value: optionValue(props.value, props.children), label: props.children, disabled: props.disabled === true });
      }
    });
  };
  visit(children);
  return entries;
}

function internalValue(value: string | null | undefined) {
  return value === "" ? EMPTY_VALUE : value;
}

function externalValue(value: string | null) {
  return value === EMPTY_VALUE || value === null ? "" : value;
}

function getKeyboardOptions(content: HTMLDivElement): HTMLElement[] {
  return Array.from(content.querySelectorAll<HTMLElement>('[role="option"]')).filter(
    (option) =>
      !option.matches('[disabled], [data-disabled], [aria-disabled="true"]') &&
      !option.closest('[hidden], [inert], [aria-hidden="true"]'),
  );
}

function getKeyboardCurrentOption(
  content: HTMLDivElement,
  options: HTMLElement[],
): HTMLElement | undefined {
  const active = content.ownerDocument.activeElement;
  return (
    options.find((option) => option === active || option.contains(active)) ??
    options.find((option) => option.getAttribute("aria-selected") === "true") ??
    options[0]
  );
}

function focusKeyboardOption(option: HTMLElement) {
  option.focus({ preventScroll: true });
  option.scrollIntoView({ block: "nearest" });
}

function focusCurrentSelectOption(content: HTMLDivElement | null) {
  if (!content?.isConnected) return;
  const options = getKeyboardOptions(content);
  const current = getKeyboardCurrentOption(content, options);
  if (!current) return;
  const active = content.ownerDocument.activeElement;
  if (current !== active && !current.contains(active)) {
    focusKeyboardOption(current);
  }
}

function handleSelectKeyboardNavigation(
  content: HTMLDivElement | null,
  event: React.KeyboardEvent<HTMLDivElement>,
) {
  if (
    !content ||
    event.defaultPrevented ||
    event.ctrlKey ||
    event.altKey ||
    event.metaKey ||
    event.shiftKey ||
    event.nativeEvent.isComposing
  ) {
    return;
  }

  if (!["ArrowUp", "ArrowDown", "Home", "End", "Enter"].includes(event.key)) {
    return;
  }

  const options = getKeyboardOptions(content);
  if (options.length === 0) return;
  const current = getKeyboardCurrentOption(content, options);
  if (!current) return;

  event.preventDefault();
  event.stopPropagation();

  if (event.key === "Enter") {
    current.click();
    return;
  }

  const currentIndex = Math.max(0, options.indexOf(current));
  let nextIndex = currentIndex;
  if (event.key === "ArrowUp") nextIndex = Math.max(0, currentIndex - 1);
  if (event.key === "ArrowDown") {
    nextIndex = Math.min(options.length - 1, currentIndex + 1);
  }
  if (event.key === "Home") nextIndex = 0;
  if (event.key === "End") nextIndex = options.length - 1;
  focusKeyboardOption(options[nextIndex]);
}

/**
 * アプリ全体で使う、HTML selectに近い移行用APIのカスタムSelect。
 *
 * popupはBase UIで描画するためOS依存の見た目にならない。既存画面を安全に
 * 移行できるよう、`option` childrenと`event.target.value`形式のonChangeを
 * 受け付ける。新規コードではonValueChangeを優先する。
 */
export function AppSelect({
  autoComplete,
  children,
  contentClassName,
  triggerContent,
  onContentKeyDownCapture,
  defaultValue,
  alignItemWithTrigger,
  disabled,
  id,
  name,
  onChange,
  onOpenChange,
  onOpenChangeComplete,
  onValueChange,
  open,
  placeholder,
  positionerClassName,
  readOnly,
  required,
  showSelectedIndicator = true,
  size = "default",
  value,
  container,
  ...triggerProps
}: AppSelectProps) {
  const contentRef = React.useRef<HTMLDivElement>(null);
  const entries = React.useMemo(() => collectEntries(children), [children]);
  const options = React.useMemo(() => entries.flatMap(entry => "group" in entry ? entry.options : [entry]), [entries]);
  const keyboardOpen = React.useRef(false);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  // 開閉は常にここで持つ。Esc が親のキー処理に飲まれても、確実に閉じてトリガーへフォーカスを戻すため。
  const [innerOpen, setInnerOpen] = React.useState(false);
  const openState = open ?? innerOpen;
  const openRef = React.useRef(openState);
  React.useEffect(() => {
    openRef.current = openState;
  }, [openState]);
  // While open, Esc closes it wherever focus is (focus can stay outside the popup, e.g. on the
  // trigger, where the popup's own key handler never sees the key).
  React.useEffect(() => {
    if (!openState) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      window.setTimeout(() => {
        if (!openRef.current) return;
        setInnerOpen(false);
        onOpenChange?.(false);
        triggerRef.current?.focus({ preventScroll: true });
      }, 0);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [openState, onOpenChange]);
  const items = React.useMemo(
    () =>
      options.map((option) => ({
        label: option.label,
        value: internalValue(option.value) as string,
      })),
    [options],
  );
  const controlledValue = internalValue(
    value === undefined || value === null ? value : String(value),
  );
  const initialValue = internalValue(
    defaultValue === undefined || defaultValue === null ? defaultValue : String(defaultValue),
  );

  const handleValueChange = (nextValue: string | null) => {
    const next = externalValue(nextValue);
    onValueChange?.(next);
    onChange?.({
      currentTarget: { value: next },
      target: { value: next },
    });
  };

  return (
    <Select
      autoComplete={autoComplete}
      defaultValue={initialValue}
      disabled={disabled}
      items={items}
      itemToStringValue={(itemValue) => externalValue(itemValue)}
      name={name}
      onOpenChange={(nextOpen, details) => {
        setInnerOpen(nextOpen);
        if (nextOpen) keyboardOpen.current = details.event?.type === "keydown";
        onOpenChange?.(nextOpen, details);
      }}
      onOpenChangeComplete={(nextOpen) => {
        if (nextOpen && keyboardOpen.current) {
          queueMicrotask(() => focusCurrentSelectOption(contentRef.current));
        }
        onOpenChangeComplete?.(nextOpen);
      }}
      onValueChange={handleValueChange}
      open={openState}
      readOnly={readOnly}
      required={required}
      value={controlledValue}
    >
      <SelectTrigger ref={triggerRef} id={id} size={size} {...triggerProps}>
        {triggerContent !== undefined ? (
          <SelectValue>{triggerContent}</SelectValue>
        ) : (
          <SelectValue placeholder={placeholder} />
        )}
      </SelectTrigger>
      <SelectContent
        ref={contentRef}
        alignItemWithTrigger={alignItemWithTrigger}
        className={contentClassName}
        onKeyDownCapture={(event) => {
          onContentKeyDownCapture?.(event);
          if (event.key === "Escape") {
            // Base UI が Esc で閉じるのが通常の経路（reason も渡る）。親のキー処理に飲まれて閉じなかった場合だけ、
            // 次のタスクで強制的に閉じてトリガーへフォーカスを戻す。
            window.setTimeout(() => {
              if (!openRef.current) return;
              setInnerOpen(false);
              onOpenChange?.(false);
              triggerRef.current?.focus({ preventScroll: true });
            }, 0);
          }
          handleSelectKeyboardNavigation(contentRef.current, event);
        }}
        positionerClassName={positionerClassName}
        container={container}
      >
        {entries.map((entry, index) => {
          const renderOption = (option: SelectOption, key: string) => (
            <SelectItem key={key} value={internalValue(option.value)} disabled={option.disabled} showIndicator={showSelectedIndicator}>
              {option.label}
            </SelectItem>
          );
          return "group" in entry ? (
            <SelectGroup key={`group:${index}`}>
              <SelectLabel>{entry.group}</SelectLabel>
              {entry.options.map((option, optionIndex) => renderOption(option, `${option.value}:${optionIndex}`))}
            </SelectGroup>
          ) : renderOption(entry, `${entry.value}:${index}`);
        })}
      </SelectContent>
    </Select>
  );
}
