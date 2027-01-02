/**
 * Native Mobile ユーザー別初回操作ガイドの共通データモデルと純粋な状態判定。
 *
 * 正本はサーバーの `users.user_settings.onboarding_guide`
 * （`GET/PATCH /api/users/me/settings`）であり、Backend / Web / Native Mobile で
 * 同一のスキーマと状態遷移規則を共有する。
 *
 * 状態遷移の規約（Web / Mobile 共通）:
 * - 初回表示判定: `version < ONBOARDING_GUIDE_VERSION` または
 *   `!completed && !skipped` のとき未完了（表示対象）。
 * - 戻る / 次へ: `current_step` を更新してサーバーへ部分 PATCH する。
 * - スキップ: `skipped: true` と現在ステップをサーバーへ永続化し、再表示しない。
 * - 完了（最終ステップ）: `completed: true, skipped: false` と最終ステップを
 *   サーバーへ永続化し、再表示しない。
 * - 閉じる（× / Android 戻るボタン）: `completed` / `skipped` は変更せず、現在セッションの
 *   表示のみ閉じる（オンラインかつ未保存の進捗があれば `current_step` のみ保存）。
 *   次回ログインや再起動時には保存済みの `current_step` から再開できる。
 */

export const ONBOARDING_GUIDE_KEY = "onboarding_guide" as const;
export const ONBOARDING_GUIDE_VERSION = 1 as const;
export const MAX_ONBOARDING_GUIDE_STEP = 1000 as const;

export type OnboardingGuideState = {
  version: number;
  completed: boolean;
  skipped: boolean;
  current_step: number;
  updated_at: string | null;
};

/**
 * クライアントから `PATCH /api/users/me/settings` へ送信できる項目。
 * `updated_at` はサーバーが付与するためクライアントからは送信しない。
 */
export type OnboardingGuidePatch = {
  version?: number;
  completed?: boolean;
  skipped?: boolean;
  current_step?: number;
};

export type OnboardingGuidePlacement = "top" | "bottom" | "left" | "right";

export type OnboardingGuideTargetId =
  | "tab-navigation"
  | "sidebar-menu"
  | "aoidots-button"
  | "settings-button";

export type OnboardingGuideStep = {
  /** ステップの安定 ID（Web / Mobile / テストで参照可能） */
  id: string;
  /** 計測・強調対象を識別するターゲット ID */
  targetId: OnboardingGuideTargetId;
  /** ステップ見出し */
  title: string;
  /** ステップ本文説明 */
  description: string;
  /** ガイドカードの優先配置方向 */
  placement: OnboardingGuidePlacement;
  /** 強調対象に対する操作ヒント（任意） */
  interactionHint?: string;
};

export function defaultOnboardingGuideState(): OnboardingGuideState {
  return {
    version: ONBOARDING_GUIDE_VERSION,
    completed: false,
    skipped: false,
    current_step: 0,
    updated_at: null,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSafeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function normalizeUpdatedAt(value: unknown): string | null {
  if (typeof value !== "string" || value.trim().length === 0) {
    return null;
  }
  const timestamp = Date.parse(value);
  return Number.isNaN(timestamp) ? null : value;
}

/**
 * サーバーから受け取った生値を安全に正規化する（不正値でも例外を投げない）。
 */
export function normalizeOnboardingGuideState(
  raw: unknown,
): OnboardingGuideState {
  const state = defaultOnboardingGuideState();
  if (!isRecord(raw)) {
    return state;
  }
  if (isSafeInteger(raw.version) && raw.version >= 1) {
    state.version = raw.version;
  }
  if (typeof raw.completed === "boolean") {
    state.completed = raw.completed;
  }
  if (typeof raw.skipped === "boolean") {
    state.skipped = raw.skipped;
  }
  if (
    isSafeInteger(raw.current_step) &&
    raw.current_step >= 0 &&
    raw.current_step <= MAX_ONBOARDING_GUIDE_STEP
  ) {
    state.current_step = raw.current_step;
  }
  state.updated_at = normalizeUpdatedAt(raw.updated_at);
  return state;
}

/**
 * `/api/users/me/settings` の応答からサーバー正本の `onboarding_guide` を抽出する。
 *
 * 本番バックエンドは常にトップレベル `onboarding_guide`（および保存済みの場合は
 * `settings.onboarding_guide`）を返す。どちらも存在しない未対応応答では `null` を返し、
 * 誤表示を防ぐ。
 */
export function extractOnboardingGuideStateFromResponse(
  response: unknown,
): OnboardingGuideState | null {
  if (!isRecord(response)) {
    return null;
  }
  if (response[ONBOARDING_GUIDE_KEY] !== undefined) {
    return normalizeOnboardingGuideState(response[ONBOARDING_GUIDE_KEY]);
  }
  const nestedSettings = response.settings;
  if (isRecord(nestedSettings) && nestedSettings[ONBOARDING_GUIDE_KEY] !== undefined) {
    return normalizeOnboardingGuideState(nestedSettings[ONBOARDING_GUIDE_KEY]);
  }
  return null;
}

/**
 * ガイドを自動表示すべきかどうかを判定する。
 *
 * - `version < currentVersion`: 将来ガイド改訂時に再表示対象とする。
 * - `version >= currentVersion`: `completed` でも `skipped` でもないとき表示する。
 */
export function shouldShowOnboardingGuide(
  state: OnboardingGuideState | null | undefined,
  currentVersion: number = ONBOARDING_GUIDE_VERSION,
): boolean {
  if (!state) return false;
  if (state.version < currentVersion) {
    return true;
  }
  return !state.completed && !state.skipped;
}

/**
 * ステップ番号を有効範囲 `[0, totalSteps - 1]` に丸める。
 */
export function clampGuideStep(step: number, totalSteps: number): number {
  if (totalSteps <= 0) return 0;
  if (!Number.isFinite(step)) return 0;
  const truncated = Math.trunc(step);
  if (truncated < 0) return 0;
  if (truncated >= totalSteps) return totalSteps - 1;
  return truncated;
}

/**
 * サーバー状態とガイド改訂バージョンを考慮した初期ステップを算出する。
 */
export function resolveInitialGuideStep(
  state: OnboardingGuideState,
  totalSteps: number,
  currentVersion: number = ONBOARDING_GUIDE_VERSION,
): number {
  if (state.version < currentVersion) {
    return 0;
  }
  return clampGuideStep(state.current_step, totalSteps);
}
