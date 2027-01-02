"use client";

import { useCallback, useEffect, useRef } from "react";
import { useConfirm } from "@/hooks/use-confirm";

type NavigateEventLike = Event & { navigationType?: string; cancelable: boolean; destination?: { key?: string; index?: number } };
type NavigationLike = EventTarget & { traverseTo?: (key: string) => unknown; currentEntry?: { index?: number } | null };

/**
 * Asks before leaving the page while there are unsaved changes: links (sidebar, ‹ 設定, panel links),
 * the browser's back / forward, and reloading or closing the tab. Returns the same question for the
 * page's own navigation (it resolves to true at once when nothing is unsaved).
 */
export function useLeaveGuard(dirty: boolean, onDiscard?: () => void, description = "このまま移動すると、エージェント編成の未保存の変更は失われます。"): () => Promise<boolean> {
  const confirm = useConfirm();
  const dirtyRef = useRef(dirty);
  const leaving = useRef(false);
  useEffect(() => { dirtyRef.current = dirty; if (!dirty) leaving.current = false; }, [dirty]);
  const ask = useCallback(async () => {
    if (!dirtyRef.current || leaving.current) return true;
    const ok = await confirm({ title: "保存していない変更があります", description, confirmLabel: "破棄して移動", cancelLabel: "このページに残る", destructive: true });
    if (ok) {
      leaving.current = true;
      onDiscard?.();
      // When nothing moved after all (a cancelled navigation), ask again next time.
      const from = window.location.href;
      window.setTimeout(() => { if (window.location.href === from) leaving.current = false; }, 2000);
    }
    return ok;
  }, [confirm, onDiscard, description]);

  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { if (!leaving.current) event.preventDefault(); };
    const click = (event: MouseEvent) => {
      if (leaving.current || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = (event.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!anchor || (anchor.target && anchor.target !== "_self") || anchor.hasAttribute("download")) return;
      const url = new URL(anchor.href, window.location.href);
      if (url.origin !== window.location.origin || (url.pathname === window.location.pathname && url.search === window.location.search)) return;
      event.preventDefault();
      event.stopPropagation();
      void ask().then(ok => { if (ok) anchor.click(); });
    };
    // Back / forward. When the browser lets the traversal be cancelled (Navigation API) it is held while
    // the dialog is open. Otherwise the URL has already moved when popstate arrives: the router never sees
    // that event, the entry is restored, and the same step is replayed only after "破棄して移動". Without
    // the Navigation API the step size is unknown, so the history is left alone (the draft is kept per tab).
    const navigation = (window as unknown as { navigation?: NavigationLike }).navigation;
    let delta: number | null = null;
    let restoring = false;
    const navigate = (event: Event) => {
      const nav = event as NavigateEventLike;
      if (leaving.current || restoring || nav.navigationType !== "traverse") return;
      if (nav.cancelable) {
        event.preventDefault();
        const key = nav.destination?.key;
        void ask().then(ok => { if (ok && key) navigation?.traverseTo?.(key); });
        return;
      }
      const from = navigation?.currentEntry?.index, to = nav.destination?.index;
      delta = typeof from === "number" && typeof to === "number" && to >= 0 && to !== from ? to - from : null;
    };
    const popstate = (event: PopStateEvent) => {
      if (leaving.current) return;
      if (restoring) { restoring = false; event.stopImmediatePropagation(); return; }
      if (delta == null) return;
      event.stopImmediatePropagation();
      const step = delta;
      delta = null;
      restoring = true;
      window.history.go(-step);
      void ask().then(ok => { if (ok) window.history.go(step); });
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", click, true);
    navigation?.addEventListener("navigate", navigate);
    window.addEventListener("popstate", popstate, true);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      document.removeEventListener("click", click, true);
      navigation?.removeEventListener("navigate", navigate);
      window.removeEventListener("popstate", popstate, true);
    };
  }, [dirty, ask]);
  return ask;
}
