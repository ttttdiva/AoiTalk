/**
 * User-facing Japanese text for animation (See-through Rig) failures.
 *
 * Transport, file-system and server errors carry English or internal wording
 * ("identity probe network request failed", "API Error 409", ExponentFileSystem
 * ENOENT). None of that may reach the screen. This module is intentionally free
 * of imports so that screens and tests can use it without the API client.
 */
export const RIG_OFFLINE_MESSAGE = 'オフラインまたは通信できないため取得できません。接続を確認してから再読込してください。';
export const RIG_NOT_CACHED_MESSAGE = 'オフラインのため表示できません。一度オンラインで開くと、以降は保存済みの内容を表示できます。';
export const RIG_SERVER_ERROR_MESSAGE = 'サーバーで問題が発生しました。しばらくしてから再試行してください。';
export const RIG_MISSING_MESSAGE = 'モデルまたは画像がサーバーに見つかりません。モデルパッケージを取り込み直してください。';
export const RIG_CONFLICT_MESSAGE = 'サーバーに保存されたモデルの状態を確認できませんでした。モデルパッケージを取り込み直してください。';
export const RIG_IDENTITY_MESSAGE = 'サーバーの本人確認に失敗しました。接続先を確認してください。';
export const RIG_TIMEOUT_MESSAGE = 'サーバーからの応答に時間がかかっています。しばらくしてから再試行してください。';

/** Offline and the device has no saved copy yet: not a failure, just unavailable. */
export class RigNotCachedError extends Error {
  constructor() {
    super(RIG_NOT_CACHED_MESSAGE);
    this.name = 'RigNotCachedError';
  }
}

const JAPANESE = /[぀-ヿ㐀-鿿]/;
// Wording that identifies a diagnostic rather than something to tell the user.
const INTERNAL = /API Error|HTTP \d{3}|Exponent|ENOENT|EACCES|FileNotFound|identity|Network request failed|\/api\/|Traceback|immutable|hash|sha256|manifest|asset|\bat \S+ \(/i;
const CONNECTION = /abort|timeout|timed out|network request failed|failed to fetch|networkerror|connection refused/i;
const STATUS_MESSAGES: Record<number, string> = {
  401: 'ログインの有効期限が切れています。ログインし直してください。',
  403: 'この操作を行う権限がありません。',
  404: RIG_MISSING_MESSAGE,
  409: RIG_CONFLICT_MESSAGE,
  410: RIG_MISSING_MESSAGE,
  413: 'ファイルが大きすぎます。',
  422: '入力内容または取り込むファイルを確認してください。',
  429: '操作が集中しています。しばらくしてから再試行してください。',
  503: 'サーバーが一時的に利用できません。しばらくしてから再試行してください。',
};

/** True for a Japanese sentence that is meant for the user (not a diagnostic). */
export function isUserFacingText(value: unknown): value is string {
  return typeof value === 'string' && JAPANESE.test(value) && !INTERNAL.test(value);
}

/** Server-curated Japanese `detail` from a FastAPI error body, if any. */
function serverDetail(error: unknown): string | undefined {
  const body = (error as { responseBody?: unknown })?.responseBody;
  if (typeof body !== 'string') return undefined;
  try {
    const detail = (JSON.parse(body) as { detail?: unknown })?.detail;
    return isUserFacingText(detail) ? detail : undefined;
  } catch {
    return undefined;
  }
}

/** Message for an HTTP failure with an optional server-provided Japanese detail. */
export function describeRigHttpFailure(status: number, detail: unknown, fallback: string): string {
  if (status < 500 || status === 503) {
    if (isUserFacingText(detail)) return detail;
    return STATUS_MESSAGES[status] ?? fallback;
  }
  return RIG_SERVER_ERROR_MESSAGE;
}

export function describeRigError(error: unknown, fallback: string): string {
  const code = (error as { code?: unknown })?.code;
  if (code === 'identity_network_failed') return RIG_OFFLINE_MESSAGE;
  if (code === 'identity_proof_invalid' || code === 'identity_mismatch' || code === 'primary_pin_missing') {
    return RIG_IDENTITY_MESSAGE;
  }
  const name = (error as { name?: unknown })?.name;
  if (name === 'RigNotCachedError') return RIG_NOT_CACHED_MESSAGE;
  if (name === 'ApiTimeoutError') return RIG_TIMEOUT_MESSAGE;
  const status = (error as { status?: unknown })?.status;
  if (typeof status === 'number' && status >= 400) {
    return describeRigHttpFailure(status, serverDetail(error), fallback);
  }
  if (!(error instanceof Error)) return fallback;
  if (isUserFacingText(error.message)) return error.message;
  if (CONNECTION.test(error.message) || name === 'AbortError') return RIG_OFFLINE_MESSAGE;
  return fallback;
}

/**
 * 404 (files missing), 409 (stored model unusable) and 410 are answers about the
 * model itself. Reloading returns the same answer until the package is imported
 * again, unlike a dropped connection or a server error.
 */
export function isRigModelUnavailable(error: unknown): boolean {
  const status = (error as { status?: unknown })?.status;
  return status === 404 || status === 409 || status === 410;
}

export type RigLoadFailure = { message: string; unavailable: boolean };

/** Japanese text for a failed model/settings load, and whether the model is definitively unusable. */
export function describeRigLoadFailure(error: unknown, fallback: string): RigLoadFailure {
  return { message: describeRigError(error, fallback), unavailable: isRigModelUnavailable(error) };
}

/** What a model view reports to its parent once loading has a definite outcome. */
export type RigLoadState = { ok: true } | ({ ok: false } & RigLoadFailure);

/** A build's stored `error` text, only when it is written for the user. */
export function rigBuildErrorText(value: unknown): string {
  return isUserFacingText(value) ? value : '';
}
