"use client";

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { useAoiDotsShortcut } from "./use-aoidots-shortcut";

export type AoiDotsContextValue = {
  open: boolean;
  chatMode: boolean;
  workspaceActive: boolean;
  setChatMode: (enabled: boolean) => void;
  toggleChatMode: () => void;
  setOpen: (open: boolean) => void;
  toggle: () => void;
  /** 一度でも開いたか。会話の部品（接続を含む）は初めて開いたときに読み込む。 */
  activated: boolean;
  /** 閉じている間に、パネルの会話が生成中・確認待ちであることをボタンへ伝える。 */
  attention: boolean;
  setAttention: (attention: boolean) => void;
  panelRef: RefObject<HTMLElement | null>;
};

const AoiDotsContext = createContext<AoiDotsContextValue | null>(null);

/**
 * どの画面からでも開ける AoiDots のパネルの開閉。シェルが持ち、ページを移っても
 * 開閉・会話・下書きを保つ。
 */
export function AoiDotsProvider({ children, pathname = null }: { children: ReactNode; pathname?: string | null }) {
  // The shell owns both presentations; the resident conversation remains mounted.
  const [chatMode, setChatModeState] = useState(false);
  const isChat = pathname === "/chat";
  const workspaceActive = isChat && chatMode;
  const [open, setOpenState] = useState(false);
  const [activated, setActivated] = useState(false);
  const [attention, setAttention] = useState(false);
  const panelRef = useRef<HTMLElement | null>(null);

  const setOpen = useCallback((next: boolean) => {
    if (next) setActivated(true);
    setOpenState(next);
  }, []);
  const toggle = useCallback(() => {
    setActivated(true);
    setOpenState((value) => !value);
  }, []);

  const setChatMode = useCallback((enabled: boolean) => {
    setChatModeState(enabled);
    setOpenState(false);
    if (enabled) setActivated(true);
  }, []);
  const toggleChatMode = useCallback(() => {
    setChatModeState(value => !value);
    setOpenState(false);
    setActivated(true);
  }, []);
  const shortcut = isChat ? toggleChatMode : toggle;
  useAoiDotsShortcut({ open: open || workspaceActive, toggle: shortcut, panelRef, capture: isChat });

  const value = useMemo<AoiDotsContextValue>(
    () => ({ open, setOpen, toggle, activated, attention, setAttention, panelRef, chatMode, workspaceActive, setChatMode, toggleChatMode }),
    [open, setOpen, toggle, activated, attention, chatMode, workspaceActive, setChatMode, toggleChatMode],
  );
  return <AoiDotsContext.Provider value={value}>{children}</AoiDotsContext.Provider>;
}

export function useAoiDots(): AoiDotsContextValue {
  const value = useContext(AoiDotsContext);
  if (!value) throw new Error("useAoiDots must be used within AoiDotsProvider");
  return value;
}

export function useOptionalAoiDots(): AoiDotsContextValue | null {
  return useContext(AoiDotsContext);
}
