"use client";

import { useEffect, useRef, type RefObject } from "react";

export const AOIDOTS_SHORTCUT = "Alt+Shift+D";
export const AOIDOTS_TRIGGER_SELECTOR = '[data-testid="aoidots-toggle"]';
const COMPOSER_INPUT_SELECTOR = "[data-chat-composer-input]";
/** 会話の部品は初回に開いたときに読み込むので、入力欄が出るまで少し待つ。 */
const COMPOSER_FOCUS_MAX_FRAMES = 120;

export function isAoiDotsShortcut(event: KeyboardEvent): boolean {
  return (
    event.altKey &&
    event.shiftKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    (event.code === "KeyD" || event.key.toLowerCase() === "d")
  );
}

function isComposing(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229;
}

function isRestorable(element: Element | null, panel: HTMLElement | null): element is HTMLElement {
  return (
    element instanceof HTMLElement &&
    element !== document.body &&
    element.isConnected &&
    !element.hasAttribute("disabled") &&
    !(panel?.contains(element) ?? false) &&
    element.getClientRects().length > 0
  );
}

/**
 * Alt+Shift+D で開閉し、開いたら入力欄へ、閉じたら開く前の場所へフォーカスを
 * 移す。IME の変換中と、押しっぱなしの連続入力には反応しない。
 */
export function useAoiDotsShortcut({
  open,
  toggle,
  panelRef,
  capture = false,
}: {
  open: boolean;
  toggle: () => void;
  panelRef: RefObject<HTMLElement | null>;
  capture?: boolean;
}) {
  const lastOutsideFocus = useRef<HTMLElement | null>(null);
  const focusWasInPanel = useRef(false);
  const wasOpen = useRef(open);

  // 閉じたときに戻す先として、パネルの外で最後にフォーカスが在った所を覚える。
  // パネルが inert になるとブラウザはフォーカスを外すので、中に在ったかも覚える。
  useEffect(() => {
    const handleFocusIn = (event: FocusEvent) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      const inside = panelRef.current?.contains(target) ?? false;
      focusWasInPanel.current = inside;
      if (!inside) lastOutsideFocus.current = target;
    };
    document.addEventListener("focusin", handleFocusIn);
    return () => document.removeEventListener("focusin", handleFocusIn);
  }, [panelRef]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || isComposing(event) || !isAoiDotsShortcut(event)) return;
      event.preventDefault();
      // Chat の画面切替はフォーカス中のエディタやポップオーバーに委ねない。
      if (capture) event.stopPropagation();
      if (event.repeat) return;
      toggle();
    };
    window.addEventListener("keydown", handleKeyDown, capture);
    return () => window.removeEventListener("keydown", handleKeyDown, capture);
  }, [toggle, capture]);

  useEffect(() => {
    const opened = !wasOpen.current && open;
    const closed = wasOpen.current && !open;
    wasOpen.current = open;

    if (closed) {
      const panel = panelRef.current;
      const active = document.activeElement;
      const insidePanel = active instanceof HTMLElement && (panel?.contains(active) ?? false);
      const blurredByInert =
        focusWasInPanel.current &&
        (active === null || active === document.body || active === document.documentElement);
      focusWasInPanel.current = false;
      if (insidePanel || blurredByInert) {
        const remembered = lastOutsideFocus.current;
        const target = isRestorable(remembered, panel)
          ? remembered
          : document.querySelector<HTMLElement>(AOIDOTS_TRIGGER_SELECTOR);
        if (isRestorable(target, panel)) target.focus({ preventScroll: true });
        else if (insidePanel) (active as HTMLElement).blur();
      }
      return;
    }
    if (!opened) return;

    const startedFrom = document.activeElement;
    let frame = 0;
    let handle = 0;
    const focusComposer = () => {
      const panel = panelRef.current;
      const input = panel?.querySelector<HTMLElement>(COMPOSER_INPUT_SELECTOR);
      // 待っている間に利用者が別の所へフォーカスを移したら、それを尊重する。
      const active = document.activeElement;
      const movedElsewhere =
        active !== startedFrom &&
        active !== document.body &&
        !(panel?.contains(active) ?? false);
      if (movedElsewhere) return;
      if (input && input.getClientRects().length > 0) {
        input.focus({ preventScroll: true });
        return;
      }
      frame += 1;
      if (frame < COMPOSER_FOCUS_MAX_FRAMES) handle = requestAnimationFrame(focusComposer);
    };
    handle = requestAnimationFrame(focusComposer);
    return () => cancelAnimationFrame(handle);
  }, [open, panelRef]);
}
