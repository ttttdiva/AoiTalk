import { createSignal, Show } from 'solid-js';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { dateTime } from '../../shell/Read';
import { api, message } from '../../platform';
import { Chunks, Empty, Source, StatusBadge, Table } from './Section';
import css from './page.module.css';
import styles from './settings.module.css';

type History = {
  logs: {
    username: string;
    action: string;
    created_at: string;
    success: boolean;
    failure_reason?: string;
    ip_address?: string;
  }[];
  total_count: number;
};

const ACTION_LABELS: Record<string, string> = {
  login: 'ログイン',
  logout: 'ログアウト',
  refresh: 'セッション更新',
  password_change: 'パスワード変更',
  password_reset: 'パスワード再設定',
};

const FAILURE_REASON_LABELS: Record<string, string> = {
  invalid_credentials: 'ユーザー名またはパスワードが一致しません',
  account_disabled: 'アカウントが無効です',
  rate_limited: '試行回数の上限に達しました',
  credential_source_required: '認証方式が選択されていません',
  unsupported_credential_source: '対応していない認証方式です',
  ad_provisioning_conflict: 'Active Directory のアカウント連携が競合しました',
  auth_provider_unavailable: '認証サーバーに接続できませんでした',
};

const path = '/api/auth/login-history?limit=100';

export default function HistoryList() {
  return (
    <Source<History> path={path} label="ログイン履歴" rows={5}>
      {(initial, refresh) => {
        const [rows, setRows] = createSignal(initial.logs);
        const [busy, setBusy] = createSignal(false);
        const [error, setError] = createSignal('');

        async function more() {
          setBusy(true);
          setError('');
          try {
            const next = await api<History>(path + '&offset=' + rows().length);
            setRows(old => [...old, ...next.logs]);
          } catch (reason) {
            setError(message(reason));
          } finally {
            setBusy(false);
          }
        }

        return (
          <>
            <div class={styles.toolbar}>
              <span class="muted">全 {initial.total_count} 件中 {rows().length} 件を表示</span>
              <RefreshOnReturn blocked={busy()} run={() => refresh()} />
            </div>
            <Show
              when={rows().length}
              fallback={<Empty title="ログインの記録はありません" />}
            >
              <Table
                headings={['日時', 'ユーザー', '操作', '結果', '接続元IP']}
                columns="10rem minmax(0,0.9fr) 7.5rem minmax(0,1.2fr) 9rem"
              >
                <Chunks items={rows()}>
                  {row => {
                    const actionText = ACTION_LABELS[row.action] ?? row.action;
                    const reasonText = row.failure_reason
                      ? (FAILURE_REASON_LABELS[row.failure_reason] ?? row.failure_reason)
                      : '';
                    const hasRawCode = Boolean(
                      (!row.success && row.failure_reason && FAILURE_REASON_LABELS[row.failure_reason])
                      || (row.action && ACTION_LABELS[row.action]),
                    );
                    return (
                      <div class={css.tr}>
                        <span data-l="日時">{dateTime(row.created_at)}</span>
                        <strong data-l="ユーザー">{row.username}</strong>
                        <span data-l="操作">{actionText}</span>
                        <div data-l="結果">
                          <div class={css.inl}>
                            <StatusBadge tone={row.success ? 'ok' : 'error'}>
                              {row.success ? '成功' : '失敗'}
                            </StatusBadge>
                            <Show when={!row.success && reasonText}><small>{reasonText}</small></Show>
                          </div>
                          <Show when={!row.success && row.failure_reason && hasRawCode}>
                            <details class={styles.inlineDetails}>
                              <summary>詳細</summary>
                              <div class={styles.inlineDetailsBody}>
                                <span>操作コード: <code>{row.action}</code></span>
                                <span>理由コード: <code>{row.failure_reason}</code></span>
                              </div>
                            </details>
                          </Show>
                        </div>
                        <span data-l="接続元IP">{row.ip_address || '—'}</span>
                      </div>
                    );
                  }}
                </Chunks>
              </Table>
            </Show>
            <Show when={rows().length < initial.total_count}>
              <div class={styles.tableFooter}>
                <button type="button" class="outline" disabled={busy()} onClick={() => void more()}>
                  次の100件を読み込む
                </button>
              </div>
            </Show>
            <Show when={error()}><p role="alert">{error()}</p></Show>
          </>
        );
      }}
    </Source>
  );
}
