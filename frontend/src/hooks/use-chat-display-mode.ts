"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import {
  safeLocalStorageGetItem,
  safeLocalStorageSetItem,
} from "@/lib/safe-storage";

export type ChatDisplayMode = "normal" | "memory";

export function chatDisplayPreferenceKey(
  userId: string | null | undefined,
): string | null {
  return userId ? `aoitalk.chat.display.${userId}` : null;
}

type SearchParamsLike = { get(name: string): string | null; toString(): string };

// localStorage は同一タブの書き込みを通知しない。値は描画のたびに読み直す
// ので購読は不要。getServerSnapshot が null を返すため、SSR と hydration 初回は
// 保存値なし（route の view だけ）で描画され、hydration 後に保存値が反映される。
const subscribeToNothing = () => () => {};
const getServerStoredMode = (): string | null => null;

/**
 * Chat の「通常 / 記憶可視化」表示モード。
 *
 * - route の `view=memory|normal` が最優先。
 * - view が無い route は、ユーザー別に保存した前回の選択へ従う。
 * - 切替ボタンは router.push の反映前でも即時に切り替える（optimistic）。
 *   optimistic な値は、それを設定した時点の route の間だけ有効で、
 *   route が変わったら route 由来の値へ戻る。
 */
export function useChatDisplayMode({
  userId,
  searchParams,
}: {
  userId: string | null | undefined;
  searchParams: SearchParamsLike;
}): {
  memoryMode: boolean;
  /** 保存と optimistic 反映だけを行う。route の更新は呼び出し側が行う。 */
  selectMode: (mode: ChatDisplayMode) => void;
} {
  const preferenceKey = chatDisplayPreferenceKey(userId);
  const routeView = searchParams.get("view");
  const routeKey = searchParams.toString();
  const storedMode = useSyncExternalStore(
    subscribeToNothing,
    () => (preferenceKey ? safeLocalStorageGetItem(preferenceKey) : null),
    getServerStoredMode,
  );
  const [optimistic, setOptimistic] = useState<{
    routeKey: string;
    memoryMode: boolean;
  } | null>(null);

  // route が明示した選択は次回以降の既定として保存する。
  useEffect(() => {
    if (!preferenceKey) return;
    if (routeView === "memory" || routeView === "normal") {
      safeLocalStorageSetItem(preferenceKey, routeView);
    }
  }, [preferenceKey, routeView]);

  const selectMode = useCallback(
    (mode: ChatDisplayMode) => {
      setOptimistic({ routeKey, memoryMode: mode === "memory" });
      if (preferenceKey) safeLocalStorageSetItem(preferenceKey, mode);
    },
    [preferenceKey, routeKey],
  );

  const routeMemoryMode =
    routeView === "memory" || (routeView !== "normal" && storedMode === "memory");
  const memoryMode =
    optimistic !== null && optimistic.routeKey === routeKey
      ? optimistic.memoryMode
      : routeMemoryMode;
  return { memoryMode, selectMode };
}
