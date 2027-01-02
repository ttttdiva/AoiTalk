"use client";

import { useCallback, useEffect, useState } from "react";
import type { ConversationParticipant } from "@/lib/chat-api";

const NO_PARTICIPANTS: ConversationParticipant[] = [];

/**
 * 会話一覧や再開APIは参加者を含まないため、グループチャットの参加者は
 * FastAPI の会話取得（参加者つき）から別に読む。取得に失敗してもヘッダー表示は
 * 一覧側の情報へ戻るだけなので、エラーは握らず空のまま扱う。
 */
async function fetchGroupParticipants(sessionId: string): Promise<ConversationParticipant[]> {
  const response = await fetch(
    `/api/python-proxy/conversations/${encodeURIComponent(sessionId)}`,
    { credentials: "include" },
  );
  if (!response.ok) throw new Error(`参加者を取得できませんでした（${response.status}）`);
  const body = (await response.json()) as {
    session?: { participants?: ConversationParticipant[] | null } | null;
  };
  return body.session?.participants ?? NO_PARTICIPANTS;
}

export function useGroupChatParticipants(sessionId: string | null) {
  const [loaded, setLoaded] = useState<{
    sessionId: string;
    participants: ConversationParticipant[];
  } | null>(null);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!sessionId) return;
    let cancelled = false;
    void fetchGroupParticipants(sessionId)
      .then((participants) => {
        if (!cancelled) setLoaded({ sessionId, participants });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [sessionId, revision]);

  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const participants =
    sessionId && loaded?.sessionId === sessionId ? loaded.participants : NO_PARTICIPANTS;
  return { participants, refresh };
}
