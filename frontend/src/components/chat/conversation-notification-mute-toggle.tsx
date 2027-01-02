"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";
import {
  getConversationNotificationMute,
  setConversationNotificationMute,
} from "@/lib/conversation-notification-mute";

type ConversationNotificationMuteToggleProps = {
  sessionId: string;
  disabled?: boolean;
  onMuteChange?: (muted: boolean) => void;
  className?: string;
};

/**
 * 会話単位の通知ミュート切替（Task b1735021 §4）。
 * ミュート中も履歴・同期・WS 配信は止めない。通知だけが抑止される。
 */
export function ConversationNotificationMuteToggle({
  sessionId,
  disabled,
  onMuteChange,
  className,
}: ConversationNotificationMuteToggleProps) {
  const [muted, setMuted] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [savingSessionId, setSavingSessionId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // 読み込み済みの会話 id。sessionId と一致しない間は「読み込み中…」表示にする
  // （effect 内での同期 setState を避けるための派生表示）。
  const [loadedSessionId, setLoadedSessionId] = useState<string | null>(null);
  const mountedRef = useRef(true);
  // 現在表示中の会話 id。非同期完了時に「まだ同じ会話か」を判定する世代ガード。
  const sessionRef = useRef(sessionId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    sessionRef.current = sessionId;
  }, [sessionId]);

  useEffect(() => {
    let cancelled = false;
    void getConversationNotificationMute(sessionId).then(
      (state) => {
        if (cancelled) return;
        setMuted(state.muted);
        setError(null);
        setLoadedSessionId(sessionId);
      },
      (err) => {
        if (cancelled) return;
        setError(
          err instanceof Error
            ? err.message
            : "通知ミュート設定を取得できませんでした",
        );
        setLoadedSessionId(sessionId);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const ready = loadedSessionId === sessionId;
  // 旧会話の保存が進行中でも、切替先の会話では保存中とみなさない。
  const savingForCurrentSession = saving && savingSessionId === sessionId;

  const toggle = useCallback(async () => {
    if (muted === null || savingForCurrentSession || disabled) return;
    const targetSessionId = sessionId;
    const next = !muted;
    setSaving(true);
    setSavingSessionId(targetSessionId);
    setError(null);
    try {
      const state = await setConversationNotificationMute(targetSessionId, next);
      // 会話切替後に遅れて返った旧会話の結果は、成功・失敗とも表示と
      // callback へ反映しない（session 世代ガード）。
      if (!mountedRef.current || sessionRef.current !== targetSessionId) return;
      setMuted(state.muted);
      onMuteChange?.(state.muted);
    } catch (err) {
      if (!mountedRef.current || sessionRef.current !== targetSessionId) return;
      setError(
        err instanceof Error
          ? err.message
          : "通知ミュート設定を変更できませんでした",
      );
    } finally {
      if (mountedRef.current && sessionRef.current === targetSessionId) {
        setSaving(false);
        setSavingSessionId(null);
      }
    }
  }, [muted, savingForCurrentSession, disabled, sessionId, onMuteChange]);

  return (
    <span
      className={cn("inline-flex flex-wrap items-center gap-2", className)}
      data-testid="conversation-notification-mute-toggle"
    >
      <span className="text-xs text-text-secondary">通知をミュート</span>
      <button
        type="button"
        role="switch"
        aria-checked={!ready || muted === null ? "mixed" : muted}
        aria-label="この会話の通知をミュート"
        disabled={disabled || !ready || muted === null || savingForCurrentSession}
        onClick={() => void toggle()}
        className={cn(
          "relative h-5 w-9 shrink-0 rounded-full transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50",
          muted ? "bg-primary" : "bg-muted-foreground/35",
        )}
      >
        <span
          className={cn(
            "absolute top-0.5 size-4 rounded-full bg-background shadow transition-transform",
            muted ? "left-[18px]" : "left-0.5",
          )}
        />
      </button>
      <span className="text-xs text-muted-foreground" role="status">
        {savingForCurrentSession
          ? "保存中…"
          : !ready || muted === null
            ? "読み込み中…"
            : muted
              ? "ミュート中"
              : "通知オン"}
      </span>
      {ready && muted ? (
        <span className="text-[11px] text-muted-foreground">
          履歴と同期は続きます
        </span>
      ) : null}
      {ready && error ? (
        <span role="alert" className="text-[11px] text-destructive">
          {error}
        </span>
      ) : null}
    </span>
  );
}
