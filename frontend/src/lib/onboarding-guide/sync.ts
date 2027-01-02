/**
 * 同一ブラウザ内の同時タブ間で操作ガイド更新を通知する軽量シグナル。
 *
 * 重要:
 * - 完了・スキップ・ステップ番号の正本はサーバー（`/api/users/me/settings`）であり、
 *   ここには完了フラグやスキップフラグを保存しない。
 * - 他タブへ「このユーザーのガイド状態がサーバー上で更新された」という通知だけを送り、
 *   受信側タブは必ずサーバーから再取得（refresh）して状態を反映する。
 */

export const ONBOARDING_GUIDE_SYNC_CHANNEL = "aoitalk:onboarding-guide-sync";
export const ONBOARDING_GUIDE_SYNC_STORAGE_KEY =
  "aoitalk:onboarding-guide-sync-ping";
export const OPEN_ONBOARDING_GUIDE_EVENT = "aoitalk:open-onboarding-guide";

export type OnboardingGuideSyncSignal = {
  type: "onboarding-guide-updated";
  userId: string;
  nonce: string;
  ts: number;
};

export function createOnboardingGuideSyncNonce(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function parseSignal(raw: unknown): OnboardingGuideSyncSignal | null {
  if (typeof raw === "string") {
    try {
      return parseSignal(JSON.parse(raw));
    } catch {
      return null;
    }
  }
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    return null;
  }
  const candidate = raw as Record<string, unknown>;
  if (
    candidate.type !== "onboarding-guide-updated" ||
    typeof candidate.userId !== "string" ||
    candidate.userId.length === 0 ||
    typeof candidate.nonce !== "string" ||
    candidate.nonce.length === 0 ||
    typeof candidate.ts !== "number"
  ) {
    return null;
  }
  return {
    type: "onboarding-guide-updated",
    userId: candidate.userId,
    nonce: candidate.nonce,
    ts: candidate.ts,
  };
}

/**
 * サーバー更新後に他タブへ再取得シグナルを通知する。
 * `BroadcastChannel` と `storage` イベントの両方を使い、どちらの環境でも確実に届くようにする。
 */
export function broadcastOnboardingGuideSync(
  userId: string,
  nonce: string = createOnboardingGuideSyncNonce(),
): string | null {
  if (typeof window === "undefined" || !userId) return null;

  const signal: OnboardingGuideSyncSignal = {
    type: "onboarding-guide-updated",
    userId,
    nonce,
    ts: Date.now(),
  };

  if (typeof BroadcastChannel !== "undefined") {
    try {
      const channel = new BroadcastChannel(ONBOARDING_GUIDE_SYNC_CHANNEL);
      channel.postMessage(signal);
      channel.close();
    } catch {
      // BroadcastChannel が制限された環境では storage イベントへフォールバックする。
    }
  }

  try {
    window.localStorage.setItem(
      ONBOARDING_GUIDE_SYNC_STORAGE_KEY,
      JSON.stringify(signal),
    );
  } catch {
    // プライベートモード等で localStorage が使えない場合は無視する。
  }

  return signal.nonce;
}

/**
 * 他タブからの更新シグナルとタブ復帰（visibilitychange）を購読し、
 * 同一ユーザーの更新通知を受けたときに `onRemoteUpdate` を呼ぶ。
 */
export function subscribeOnboardingGuideSync(options: {
  userId: string;
  ignoreNonce?: (nonce: string) => boolean;
  onRemoteUpdate: () => void;
  refreshOnVisibility?: boolean;
}): () => void {
  if (typeof window === "undefined" || !options.userId) {
    return () => {};
  }

  const seenNonces = new Set<string>();
  const handleSignal = (signal: OnboardingGuideSyncSignal | null) => {
    if (!signal || signal.userId !== options.userId) return;
    if (options.ignoreNonce?.(signal.nonce)) return;
    if (seenNonces.has(signal.nonce)) return;
    seenNonces.add(signal.nonce);
    if (seenNonces.size > 32) {
      const first = seenNonces.values().next().value;
      if (first) seenNonces.delete(first);
    }
    options.onRemoteUpdate();
  };

  let channel: BroadcastChannel | null = null;
  if (typeof BroadcastChannel !== "undefined") {
    try {
      channel = new BroadcastChannel(ONBOARDING_GUIDE_SYNC_CHANNEL);
      channel.onmessage = (event: MessageEvent) => {
        handleSignal(parseSignal(event.data));
      };
    } catch {
      channel = null;
    }
  }

  const onStorage = (event: StorageEvent) => {
    if (event.key !== ONBOARDING_GUIDE_SYNC_STORAGE_KEY || !event.newValue) {
      return;
    }
    handleSignal(parseSignal(event.newValue));
  };
  window.addEventListener("storage", onStorage);

  const onVisibilityChange = () => {
    if (
      options.refreshOnVisibility !== false &&
      typeof document !== "undefined" &&
      document.visibilityState === "visible"
    ) {
      options.onRemoteUpdate();
    }
  };
  document.addEventListener("visibilitychange", onVisibilityChange);

  return () => {
    if (channel) {
      try {
        channel.close();
      } catch {
        // ignore
      }
    }
    window.removeEventListener("storage", onStorage);
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };
}
