import { createEffect, createSignal, For, Show } from 'solid-js';
import {
  healthApi,
  type DriveFolderItem,
  type DriveHealthSettings,
  type DriveHealthSummary,
} from './healthApi';
import { MetricBarChart } from './HealthCharts';
import h from './Health.module.css';

const PERIODS: ReadonlyArray<readonly ['day' | 'week' | 'month', string]> = [
  ['day', '日別'],
  ['week', '週別'],
  ['month', '月別'],
];

const METRIC_LABELS: Record<string, { label: string; useTotal: boolean }> = {
  steps: { label: '歩数', useTotal: true },
  sleep_minutes: { label: '睡眠時間', useTotal: true },
  heart_rate: { label: '心拍数', useTotal: false },
  resting_heart_rate: { label: '安静時心拍数', useTotal: false },
  spo2: { label: '血中酸素 (SpO2)', useTotal: false },
  weight_kg: { label: '体重', useTotal: false },
  calories_kcal: { label: '消費カロリー', useTotal: true },
  distance_m: { label: '移動距離', useTotal: true },
};

export function WearableTab(props: { onRefresh: () => void }) {
  const [period, setPeriod] = createSignal<'day' | 'week' | 'month'>('day');
  const [settings, setSettings] = createSignal<DriveHealthSettings | null>(null);
  const [summary, setSummary] = createSignal<DriveHealthSummary | null>(null);
  const [folders, setFolders] = createSignal<DriveFolderItem[]>([]);
  const [selectedFolders, setSelectedFolders] = createSignal<string[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [message, setMessage] = createSignal<string | null>(null);

  async function loadAll(currentPeriod = period()) {
    try {
      const [st, sm] = await Promise.all([
        healthApi.driveSettings(),
        healthApi.driveSummary(currentPeriod),
      ]);
      setSettings(st);
      setSelectedFolders(st.folder_ids);
      setSummary(sm);
      if (st.connected) {
        const fl = await healthApi.driveFolders().catch(() => []);
        setFolders(fl);
      } else {
        setFolders([]);
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'ウェアラブルデータの読み込みに失敗しました。');
    }
  }

  createEffect(
    () => period(),
    (p) => {
      void loadAll(p);
    },
  );

  async function connectDrive() {
    setBusy(true);
    setMessage(null);
    try {
      const res = await healthApi.driveConnect();
      if (res.authorization_url) {
        window.open(res.authorization_url, '_blank', 'noopener,noreferrer');
        setMessage('Google Drive 認証画面を開きました。認可後に戻ると自動で更新されます（「今すぐ同期」も使えます）。');
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Google Drive連携の開始に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  function toggleFolder(id: string) {
    setSelectedFolders((prev) =>
      prev.includes(id) ? prev.filter((f) => f !== id) : [...prev, id],
    );
  }

  async function saveFolders(enabled: boolean) {
    setBusy(true);
    setMessage(null);
    try {
      const st = await healthApi.driveConfig(selectedFolders(), enabled);
      setSettings(st);
      setMessage('同期フォルダ設定を保存しました。');
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'フォルダ設定の保存に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function runSync() {
    setBusy(true);
    setMessage(null);
    try {
      const st = await healthApi.driveSync();
      setSettings(st);
      await loadAll(period());
      props.onRefresh();
      setMessage('Google Drive からの同期が完了しました。');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '同期に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setMessage(null);
    try {
      const st = await healthApi.driveDisconnect(false);
      setSettings(st);
      setFolders([]);
      setSelectedFolders([]);
      await loadAll(period());
      props.onRefresh();
      setMessage('Google Drive 連携を解除しました（取り込み済み履歴は保持しています）。');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '連携解除に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  const metricGroups = () => {
    const sm = summary();
    if (!sm) return [];
    const grouped = new Map<string, typeof sm.rows>();
    for (const row of sm.rows) {
      const arr = grouped.get(row.metric) ?? [];
      arr.push(row);
      grouped.set(row.metric, arr);
    }
    return Array.from(grouped.entries()).map(([metric, rows]) => {
      const meta = METRIC_LABELS[metric] ?? { label: metric, useTotal: false };
      return { metric, label: meta.label, useTotal: meta.useTotal, unit: rows[0]?.unit ?? '', rows };
    });
  };

  return (
    <>
      <section class={h.card} aria-label="Google Drive Health Sync 連携">
        <div class={h.cardHeader}>
          <h2 class={h.cardTitle}>Google Drive（Health Sync）連携</h2>
          <div class={h.row}>
            <Show when={settings()}>
              {(st) => (
                <>
                  <span class={st().connected ? `${h.badge} ${h.badgeAccent}` : h.badge}>
                    {st().connected ? `接続済み (${st().email || 'Google'})` : '未接続'}
                  </span>
                  <span class={h.badge}>状態: {st().sync_status}</span>
                  <span class={h.badge}>取込ファイル: {st().imported_files}</span>
                </>
              )}
            </Show>
          </div>
        </div>

        <Show when={settings()}>
          {(st) => (
            <>
              <div class={h.row}>
                <Show when={!st().connected}>
                  <button type="button" disabled={busy() || !st().configured} onClick={() => void connectDrive()}>
                    Google Drive を接続
                  </button>
                </Show>
                <Show when={st().connected}>
                  <button type="button" disabled={busy()} onClick={() => void runSync()}>
                    今すぐ同期
                  </button>
                  <button type="button" class={h.dangerBtn} disabled={busy()} onClick={() => void disconnect()}>
                    連携を解除
                  </button>
                </Show>
              </div>

              <Show when={!st().configured}>
                <p class={h.muted}>Google OAuth クライアント設定が未構成のため、接続を開始できません。</p>
              </Show>

              <Show when={st().connected && folders().length > 0}>
                <div class={h.field}>
                  <span>同期対象の Health Sync フォルダを選択</span>
                  <div class={h.row}>
                    <For each={folders()}>
                      {(folder) => (
                        <label class={h.checkRow}>
                          <input
                            type="checkbox"
                            checked={selectedFolders().includes(folder.id)}
                            onChange={() => toggleFolder(folder.id)}
                          />
                          <span>{folder.name}</span>
                        </label>
                      )}
                    </For>
                  </div>
                  <div class={h.row}>
                    <button type="button" disabled={busy()} onClick={() => void saveFolders(true)}>
                      フォルダを保存して自動同期を有効化
                    </button>
                    <button type="button" disabled={busy()} onClick={() => void saveFolders(false)}>
                      自動同期を一時停止
                    </button>
                  </div>
                </div>
              </Show>
            </>
          )}
        </Show>

        <Show when={message()}>
          <p class={h.muted} role="status">{message()}</p>
        </Show>
      </section>

      <section class={h.card} aria-label="スマートウォッチ推移グラフ">
        <div class={h.cardHeader}>
          <h2 class={h.cardTitle}>ウェアラブル推移</h2>
          <div class={h.row} role="group" aria-label="集計期間">
            <For each={PERIODS}>
              {([p, label]) => (
                <button
                  type="button"
                  aria-pressed={period() === p ? 'true' : 'false'}
                  onClick={() => setPeriod(p)}
                >
                  {label}
                </button>
              )}
            </For>
          </div>
        </div>

        <Show when={summary()}>
          {(sm) => (
            <>
              <div class={h.row}>
                <span class={sm().status === 'stale' ? `${h.badge} ${h.badgeDanger}` : h.badge}>
                  鮮度: {sm().status}
                </span>
                <span class={h.muted}>
                  期間: {sm().start} 〜 {sm().end}
                  <Show when={sm().skipped_files > 0}> / スキップ: {sm().skipped_files}件</Show>
                </span>
              </div>

              <Show when={sm().unknown_columns.length > 0}>
                <p class={h.disclaimer}>
                  未知のCSVヘッダが検出されました（データは安全にスキップ済み）: {sm().unknown_columns.join(', ')}
                </p>
              </Show>

              <Show when={metricGroups().length > 0} fallback={<p class={h.muted}>この期間のウェアラブルデータはまだありません。</p>}>
                <div class={h.grid2}>
                  <For each={metricGroups()}>
                    {(grp) => (
                      <div class={h.kpiCard}>
                        <MetricBarChart
                          title={grp.label}
                          unit={grp.unit}
                          rows={grp.rows}
                          useTotal={grp.useTotal}
                        />
                      </div>
                    )}
                  </For>
                </div>
              </Show>

              <Show when={sm().coverage.length > 0}>
                <div class={h.tableWrap}>
                  <table class={h.table}>
                    <thead>
                      <tr>
                        <th>指標</th>
                        <th>記録日数</th>
                        <th>未記録日数</th>
                        <th>本日分</th>
                      </tr>
                    </thead>
                    <tbody>
                      <For each={sm().coverage}>
                        {(cov) => (
                          <tr>
                            <td>{METRIC_LABELS[cov.metric]?.label ?? cov.metric}</td>
                            <td>{cov.recorded_days}日</td>
                            <td>{cov.missing_days}日</td>
                            <td>{cov.today_recorded === null ? '-' : cov.today_recorded ? 'あり' : '未記録'}</td>
                          </tr>
                        )}
                      </For>
                    </tbody>
                  </table>
                </div>
              </Show>
            </>
          )}
        </Show>
      </section>
    </>
  );
}
