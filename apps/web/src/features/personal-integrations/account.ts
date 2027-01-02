import { createSignal, onSettled } from 'solid-js';
import { readBeforeWrite } from '../settings/autosave';
import { api, ApiError, sessionExpired, type RequestOptions, type ScreenProps } from '../../platform';

export interface CalendarSettings {
  configured:boolean;
  connected:boolean;
  email?:string|null;
  calendar_id:string;
  default_action:'create_event'|'open_template';
  default_event_reminder_minutes:number;
}

export function personalActor(screen: ScreenProps) {
  return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' && screen.capabilities?.profile === 'personal' &&
    screen.user?.id && !screen.user.password_reset_required ? screen.user.id : '';
}

export class IntegrationError extends Error {}

/** Codes of the scanned-document Drive connection (also stored as its sync status). */
export const documentDriveCodes:Record<string,string> = {
  archive_missing:'書類の保存先（個人Docsの書類アーカイブ）がありません。',
  trash_scope_required:'ゴミ箱への移動には「移動もする」権限で接続し直してください。',
  connection_retry:'接続の状態が変わりました。再読み込みしてください。',
  sync_not_enabled:'取込が有効ではありません。',
  receipt_not_found:'取込の記録が見つかりません。一覧を更新してください。',
  receipt_other_folder:'別のフォルダまたはアカウントの記録のため操作できません。',
  drive_unavailable:'Driveに接続できませんでした。',
  drive_download_failed:'Driveからダウンロードできませんでした。',
  drive_file_changed:'Drive側で変更または移動されました。',
  file_too_large:'ファイルが大きすぎます。',
  incomplete_drive_listing:'Driveの一覧を最後まで取得できませんでした。',
  drive_listing_limit:'Driveの一覧が多すぎて最後まで取得できませんでした。',
  drive_pagination_loop:'Driveの一覧を最後まで取得できませんでした。',
  google_unavailable:'Googleに接続できませんでした。',
  oauth_token_failed:'Googleの認証を完了できませんでした。もう一度接続してください。',
  oauth_not_configured:'サーバーのOAuth設定が必要です。',
  oauth_not_completed:'認証が完了しませんでした。もう一度接続してください。',
  invalid_oauth_state:'認証の有効時間が切れました。もう一度接続してください。',
  offline_drive_consent_required:'表示された権限をすべて許可して接続し直してください。',
  google_account_unknown:'Googleアカウントを確認できません。もう一度接続してください。',
  invalid_scope:'権限の指定を確認できません。もう一度接続してください。',
};

export function describeFailure(reason:unknown) {
  if (reason instanceof IntegrationError) return reason.message;
  if (reason instanceof ApiError) {
    const known = documentDriveCodes[reason.code || reason.message];
    if (known) return known;
    switch (reason.code || reason.message) {
      case 'reauthorization_required':
      case 'not_connected':
      case 'invalid_grant': return '連携の有効期限が切れました。もう一度接続してください。';
      case 'invalid_folder_selection':
      case 'health_folder_missing': return 'フォルダが変更されました。一覧を再取得してください。';
      case 'select_health_folders': return '同期するフォルダを選択してください。';
      case 'drive_permission_or_api_disabled': return 'Driveの読み取り権限とAPI設定を確認してください。';
      case 'web_session_required': return 'ブラウザで本人確認が必要です。再度ログインしてください。';
    }
    if (reason.status === 403 || reason.status === 401) return '本人確認または連携の許可が必要です。ログイン状態を確認してください。';
    if (reason.status === 503) return 'サーバーの連携設定を確認してください。';
    if (reason.status === 429) return '利用上限に達しました。時間をおいてお試しください。';
    if (reason.status === 409) return '状態が変わりました。再読み込みして接続を確認してください。';
    if (reason.status === 0) return '接続を確認できません。通信の状態を確認してください。';
  }
  // Provider responses can contain email addresses, credentials or internal IDs.
  return '処理を確認できませんでした。接続状態と権限を確認してください。';
}

export function createAccount(screen:()=>ScreenProps, actor:string) {
  const life = new AbortController();
  const [busy,setBusy] = createSignal(false);
  const [saving,setSaving] = createSignal(false);
  const [notice,setNotice] = createSignal('');
  const [error,setError] = createSignal('');
  const [expired,setExpired] = createSignal(false);
  let pending = false;

  onSettled(() => {
    const invalidate = () => {
      setExpired(true);
      setBusy(false);
      setSaving(false);
      setError('');
      setNotice('');
      life.abort();
    };
    window.addEventListener(sessionExpired, invalidate);
    return () => {
      life.abort();
      window.removeEventListener(sessionExpired, invalidate);
    };
  });

  function active() {
    return !life.signal.aborted && personalActor(screen()) === actor;
  }
  function requireActive() {
    if (!active()) throw new DOMException('終了した操作です。','AbortError');
    if (!screen().online) throw new IntegrationError('オフラインです。接続後に再度お試しください。');
  }
  async function verify() {
    requireActive();
    const session = await api<{authenticated:boolean; user?:{id:string;password_reset_required?:boolean}}>(
      '/api/v2/session', {signal:life.signal}).catch(error => {
        if (active() && error instanceof ApiError && error.status === 401) window.dispatchEvent(new Event(sessionExpired));
        throw error;
      });
    requireActive();
    if (!session.authenticated || !session.user || session.user.id !== actor || session.user.password_reset_required) {
      setExpired(true);
      window.dispatchEvent(new Event(sessionExpired));
      throw new IntegrationError('本人確認が必要です。再度ログインしてください。');
    }
  }
  async function request<T>(path:string, init:RequestOptions={}) {
    await verify();
    requireActive();
    const signal = init.signal ? AbortSignal.any([init.signal,life.signal]) : life.signal;
    signal.throwIfAborted();
    const response = await api<T>(path,{...init,signal});
    await verify();
    return response;
  }
  async function run(action:()=>Promise<string>, mutation=true) {
    if (pending || !active()) return;
    pending = true;
    setSaving(mutation);
    setBusy(true);
    setError('');
    setNotice('');
    try {
      requireActive();
      const result = await action();
      if (active()) setNotice(result);
    } catch (reason) {
      if (active()) setError(describeFailure(reason));
    } finally {
      pending = false;
      if (active()) { setBusy(false); setSaving(false); }
    }
  }
  /**
   * 設定の自動保存。画面を離れても・閉じても続くよう、この画面の寿命には結び付けない。
   * init は送る直前に呼ぶ（本人確認の間に変わった最後の値を送るため）。失敗は安全な文に直して投げる。
   */
  async function save<T>(path:string, init:() => RequestOptions) {
    if (expired() || personalActor(screen()) !== actor) throw new ApiError(403,'本人確認が必要です。再度ログインしてください。');
    if (!screen().online) throw new ApiError(400,'オフラインです。接続後に再度お試しください。');
    try {
      const same = await readBeforeWrite(async signal => {
        const session = await api<{authenticated:boolean; user?:{id:string}}>('/api/v2/session',{signal});
        return session.authenticated && session.user?.id === actor;
      }, true);
      if (!same) {
        setExpired(true);
        window.dispatchEvent(new Event(sessionExpired));
        throw new ApiError(403,'本人確認が必要です。再度ログインしてください。');
      }
      return await api<T>(path,{...init(),keepalive:true});
    } catch (reason) {
      if (reason instanceof ApiError) throw new ApiError(reason.status,describeFailure(reason),reason.code);
      throw reason;
    }
  }
  return { actor, active, signal:life.signal, request, save, verify, run, error, notice, expired, busy, saving };
}

export type Account = ReturnType<typeof createAccount>;
