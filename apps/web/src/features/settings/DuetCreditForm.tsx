import { createSignal, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import type { components } from '../../openapi';
import { api, json } from '../../platform';
import { createCommand, Result } from './Connections';
import { Row } from './Section';
import css from './page.module.css';
import styles from './settings.module.css';

type Limits = components['schemas']['ProviderUsageLimitsResponse'];

export function DuetCreditForm(props: { online: boolean; refresh: () => void }) {
  const command = createCommand();
  const [weeklyUsed, setWeeklyUsed] = createSignal('');
  const [weeklyLimit, setWeeklyLimit] = createSignal('');
  const [weeklyReset, setWeeklyReset] = createSignal('');
  const [dailyState, setDailyState] = createSignal<'limited' | 'not_limited' | 'unknown'>('unknown');
  const [dailyUsed, setDailyUsed] = createSignal('');
  const [dailyLimit, setDailyLimit] = createSignal('');
  const [dailyReset, setDailyReset] = createSignal('');
  const [confirmed, setConfirmed] = createSignal(false);

  function meter(used: string, limit: string, reset: string) {
    if (!used.trim() || !limit.trim() || !Number.isFinite(Number(used)) ||
      !Number.isFinite(Number(limit)) || Number(used) < 0 || Number(limit) <= 0) {
      throw new Error('公式画面の使用額・上限を確認して入力してください。');
    }
    return { used: Number(used), limit: Number(limit), resets_at: reset ? new Date(reset).toISOString() : null };
  }

  function save() {
    if (!confirmed() || !props.online) return;
    const weekly = [weeklyUsed(), weeklyLimit(), weeklyReset()] as const;
    const daily = [dailyUsed(), dailyLimit(), dailyReset()] as const;
    const dailyLimitState = dailyState();
    const refresh = props.refresh;
    void command.invoke(async () => {
      await api<Limits>('/api/provider-usage/claude-duet/credit', json('PUT', {
        weekly: meter(...weekly),
        daily_limit_state: dailyLimitState,
        daily: dailyLimitState === 'limited' ? meter(...daily) : null,
        same_account_confirmed: true,
      }));
      refresh();
      return '本人確認値を保存しました。';
    });
  }

  return (
    <div>
      <a href="https://claude.ai/settings/usage" target="_blank" rel="noopener noreferrer">Claude公式の使用量を開く</a>
      <form onSubmit={e => { e.preventDefault(); save(); }}>
        <div class={css.rows}>
          <Row label="週次使用額">
            <input
              aria-label="週次使用額（USD）"
              type="number"
              min="0"
              step="0.01"
              required
              value={weeklyUsed()}
              onInput={e => setWeeklyUsed(e.currentTarget.value)}
            />
            <span class={css.unit}>USD</span>
          </Row>
          <Row label="週次上限">
            <input
              aria-label="週次上限（USD）"
              type="number"
              min="0.01"
              step="0.01"
              required
              value={weeklyLimit()}
              onInput={e => setWeeklyLimit(e.currentTarget.value)}
            />
            <span class={css.unit}>USD</span>
          </Row>
          <Row label="週次リセット日時">
            <SingleDateField label="週次リセット日時" withTime value={weeklyReset()} onChange={setWeeklyReset} />
          </Row>
          <Row label="24時間上限">
            <select
              aria-label="24時間上限"
              value={dailyState()}
              onChange={e => setDailyState(e.currentTarget.value as ReturnType<typeof dailyState>)}
            >
              <option value="unknown">未確認</option>
              <option value="limited">あり</option>
              <option value="not_limited">なしと確認済み</option>
            </select>
          </Row>
          <Show when={dailyState() === 'limited'}>
            <Row label="24時間使用額">
              <input
                aria-label="24時間使用額（USD）"
                type="number"
                min="0"
                step="0.01"
                required
                value={dailyUsed()}
                onInput={e => setDailyUsed(e.currentTarget.value)}
              />
              <span class={css.unit}>USD</span>
            </Row>
            <Row label="24時間上限（USD）">
              <input
                aria-label="24時間上限（USD）"
                type="number"
                min="0.01"
                step="0.01"
                required
                value={dailyLimit()}
                onInput={e => setDailyLimit(e.currentTarget.value)}
              />
              <span class={css.unit}>USD</span>
            </Row>
            <Row label="24時間リセット日時">
              <SingleDateField label="24時間リセット日時" withTime value={dailyReset()} onChange={setDailyReset} />
            </Row>
          </Show>
          <Row label="Duetと同じアカウントの使用量を公式画面で確認済み">
            <input
              type="checkbox"
              aria-label="設定済みDuetと同一アカウントの現在の公式画面を確認した"
              checked={confirmed()}
              onChange={e => setConfirmed(e.currentTarget.checked)}
            />
          </Row>
        </div>
        <div class={styles.toolbar}>
          <button type="submit" class="primary" disabled={!confirmed() || !props.online || command.busy()}>
            確認値を保存
          </button>
        </div>
        <Result command={command} />
      </form>
    </div>
  );
}
