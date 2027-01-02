import { createSignal, For, Show } from 'solid-js';
import {
  healthApi,
  type HealthDomain,
  type HealthOverviewResponse,
  type HealthPreferences,
} from './healthApi';
import h from './Health.module.css';

const DOMAIN_OPTIONS: ReadonlyArray<readonly [HealthDomain, string]> = [
  ['wearable', 'スマートウォッチ'],
  ['checkups', '健診・検査'],
  ['meals', '食事記録'],
  ['logs', '体調・バイタル'],
  ['plans', '目標・受診予定'],
];

export function OverviewTab(props: {
  overview: HealthOverviewResponse | null;
  preferences: HealthPreferences | null;
  onPreferencesChange: (prefs: HealthPreferences) => void;
  onRefresh: () => void;
  onJumpTab: (tab: 'wearable' | 'checkups' | 'meals' | 'logs' | 'visit') => void;
}) {
  const [savingPrefs, setSavingPrefs] = createSignal(false);
  const [taskBusyId, setTaskBusyId] = createSignal<string | null>(null);
  const [statusMsg, setStatusMsg] = createSignal<string | null>(null);

  async function patchPrefs(patch: Partial<HealthPreferences>) {
    const previous = props.preferences;
    if (previous) {
      props.onPreferencesChange({ ...previous, ...patch });
    }
    setSavingPrefs(true);
    setStatusMsg(null);
    try {
      const updated = await healthApi.updatePreferences(patch);
      props.onPreferencesChange(updated);
      setStatusMsg('AI連携設定を保存しました。');
    } catch (err) {
      if (previous) props.onPreferencesChange(previous);
      setStatusMsg(err instanceof Error ? err.message : '設定の保存に失敗しました。');
    } finally {
      setSavingPrefs(false);
    }
  }

  function toggleDomain(domain: HealthDomain) {
    const current = props.preferences?.allowed_domains ?? [];
    const next = current.includes(domain)
      ? current.filter((d) => d !== domain)
      : [...current, domain];
    void patchPrefs({ allowed_domains: next });
  }

  async function createTask(planId: string) {
    setTaskBusyId(planId);
    setStatusMsg(null);
    try {
      const res = await healthApi.createPlanTask(planId);
      setStatusMsg(res.created ? `タスク「${res.title}」を作成しました。` : `既存タスク「${res.title}」と連携済みです。`);
      props.onRefresh();
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : 'タスク作成に失敗しました。');
    } finally {
      setTaskBusyId(null);
    }
  }

  return (
    <Show when={props.overview} fallback={<p class={h.muted}>健康サマリーを読み込み中...</p>}>
      {(ov) => (
        <>
          <section class={h.heroCard} aria-label="今日の一枚">
            <div class={h.between}>
              <h2 class={h.cardTitle}>今日の一枚（{ov().today_jst}）</h2>
              <div class={h.row}>
                <span class={h.badge}>同期状態: {ov().wearable_status}</span>
                <button type="button" onClick={() => props.onJumpTab('visit')}>受診用サマリー</button>
              </div>
            </div>
            <Show
              when={ov().today_summary_lines.length > 0}
              fallback={<p class={h.muted}>まだ十分な記録がありません。スマートウォッチ同期や体調ログから始められます。</p>}
            >
              <ul class={h.heroLines}>
                <For each={ov().today_summary_lines}>{(line) => <li>{line}</li>}</For>
              </ul>
            </Show>
            <Show when={ov().unknown_csv_columns.length > 0}>
              <p class={h.muted}>
                未対応のCSV列を検出しました（解析はスキップ）: {ov().unknown_csv_columns.join(', ')}
              </p>
            </Show>
            <div class={h.kpiGrid}>
              <For each={ov().highlights}>
                {(item) => (
                  <div class={h.kpiCard} data-status={item.status}>
                    <span class={h.kpiLabel}>{item.label}</span>
                    <span class={h.kpiValue}>{item.summary}</span>
                  </div>
                )}
              </For>
            </div>
          </section>

          <Show when={ov().insights.length > 0}>
            <section class={h.card} aria-label="気づきと変化">
              <h2 class={h.cardTitle}>気づき・ベースライン変化</h2>
              <div class={h.insightList}>
                <For each={ov().insights}>
                  {(ins) => (
                    <article class={h.insightItem} data-severity={ins.severity}>
                      <div class={h.between}>
                        <strong>{ins.title}</strong>
                        <span class={ins.severity === 'caution' ? `${h.badge} ${h.badgeDanger}` : h.badge}>
                          {ins.kind}
                        </span>
                      </div>
                      <p style={{ margin: '0' }}>{ins.detail}</p>
                      <Show when={ins.disclaimer}>
                        <span class={h.muted}>{ins.disclaimer}</span>
                      </Show>
                    </article>
                  )}
                </For>
              </div>
            </section>
          </Show>

          <div class={h.grid2}>
            <section class={h.card}>
              <div class={h.cardHeader}>
                <h2 class={h.cardTitle}>最新の健診・要注意項目</h2>
                <button type="button" onClick={() => props.onJumpTab('checkups')}>健診を開く</button>
              </div>
              <Show
                when={ov().latest_checkup}
                fallback={<p class={h.muted}>健診・検査記録はまだありません。</p>}
              >
                {(ck) => (
                  <>
                    <div class={h.between}>
                      <span>{ck().exam_date} {ck().facility_name || ck().exam_type}</span>
                      <span class={h.badge}>{ck().extraction_status}</span>
                    </div>
                    <Show
                      when={ov().checkup_abnormal_items.length > 0}
                      fallback={<p class={h.muted}>基準範囲外の確定項目はありません。</p>}
                    >
                      <div>
                        <For each={ov().checkup_abnormal_items}>
                          {(it) => (
                            <div class={h.listItem}>
                              <div class={h.between}>
                                <strong>{it.raw_name}</strong>
                                <span class={`${h.badge} ${h.badgeDanger}`}>
                                  {it.raw_value} {it.unit} ({it.computed_flag})
                                </span>
                              </div>
                            </div>
                          )}
                        </For>
                      </div>
                    </Show>
                  </>
                )}
              </Show>
            </section>

            <section class={h.card}>
              <div class={h.cardHeader}>
                <h2 class={h.cardTitle}>直近の受診予定・目標</h2>
                <button type="button" onClick={() => props.onJumpTab('logs')}>予定を管理</button>
              </div>
              <Show
                when={ov().upcoming_care_plans.length > 0 || ov().active_goals.length > 0}
                fallback={<p class={h.muted}>予定・目標はまだ登録されていません。</p>}
              >
                <div>
                  <For each={ov().upcoming_care_plans}>
                    {(plan) => (
                      <div class={h.listItem}>
                        <div class={h.between}>
                          <strong>{plan.title}</strong>
                          <span class={h.badge}>{plan.due_date || plan.kind}</span>
                        </div>
                        <div class={h.row}>
                          <Show
                            when={!plan.linked_task_id}
                            fallback={<span class={`${h.badge} ${h.badgeAccent}`}>タスク連携済み</span>}
                          >
                            <button
                              type="button"
                              disabled={taskBusyId() === plan.id}
                              onClick={() => void createTask(plan.id)}
                            >
                              {taskBusyId() === plan.id ? '作成中...' : 'AoiTalkタスク作成'}
                            </button>
                          </Show>
                        </div>
                      </div>
                    )}
                  </For>
                  <For each={ov().active_goals}>
                    {(goal) => (
                      <div class={h.listItem}>
                        <div class={h.between}>
                          <span>目標: {goal.title}</span>
                          <Show when={goal.target_value !== null}>
                            <span class={h.badge}>{goal.target_value} {goal.unit}</span>
                          </Show>
                        </div>
                      </div>
                    )}
                  </For>
                </div>
              </Show>
            </section>
          </div>

          <div class={h.grid2}>
            <section class={h.card}>
              <div class={h.cardHeader}>
                <h2 class={h.cardTitle}>食事・体調の直近記録</h2>
                <button type="button" onClick={() => props.onJumpTab('meals')}>食事を開く</button>
              </div>
              <p class={h.muted}>
                直近30日の食事記録日数: <strong class={h.num}>{ov().meal_recorded_days_30d}日</strong>（未記録日は欠食や0kcalとして扱いません）
              </p>
              <Show when={ov().recent_logs.length > 0} fallback={<p class={h.muted}>体調ログはまだありません。</p>}>
                <div>
                  <For each={ov().recent_logs.slice(0, 4)}>
                    {(log) => (
                      <div class={h.listItem}>
                        <div class={h.between}>
                          <span>{log.summary}</span>
                          <span class={h.badge}>{log.logged_date_jst}</span>
                        </div>
                      </div>
                    )}
                  </For>
                </div>
              </Show>
            </section>

            <section class={h.card} aria-label="AI連携とプライバシー設定">
              <h2 class={h.cardTitle}>AI連携・プライバシー制御</h2>
              <Show when={props.preferences} fallback={<p class={h.muted}>設定を読み込み中...</p>}>
                {(prefs) => (
                  <>
                    <label class={h.checkRow}>
                      <input
                        type="checkbox"
                        checked={prefs().ai_chat_enabled}
                        disabled={savingPrefs()}
                        onChange={(e) => void patchPrefs({ ai_chat_enabled: e.currentTarget.checked })}
                      />
                      <span>プライベートチャットからの健康データ参照を許可</span>
                    </label>
                    <label class={h.checkRow}>
                      <input
                        type="checkbox"
                        checked={prefs().require_privacy_guard}
                        disabled={savingPrefs()}
                        onChange={(e) => void patchPrefs({ require_privacy_guard: e.currentTarget.checked })}
                      />
                      <span>画像解析時に外部送信プライバシーガードを強制</span>
                    </label>
                    <label class={h.checkRow}>
                      <input
                        type="checkbox"
                        checked={prefs().insights_notifications_enabled}
                        disabled={savingPrefs()}
                        onChange={(e) => void patchPrefs({ insights_notifications_enabled: e.currentTarget.checked })}
                      />
                      <span>変化・受診期限の気づきを表示</span>
                    </label>
                    <div class={h.row} role="group" aria-label="AIに公開する領域">
                      <For each={DOMAIN_OPTIONS}>
                        {([domain, label]) => (
                          <label class={h.checkRow}>
                            <input
                              type="checkbox"
                              checked={prefs().allowed_domains.includes(domain)}
                              disabled={savingPrefs() || !prefs().ai_chat_enabled}
                              onChange={() => toggleDomain(domain)}
                            />
                            <span>{label}</span>
                          </label>
                        )}
                      </For>
                    </div>
                    <p class={h.muted}>{prefs().privacy_notice}</p>
                  </>
                )}
              </Show>
              <Show when={statusMsg()}>
                <p class={h.muted} role="status">{statusMsg()}</p>
              </Show>
            </section>
          </div>

          <p class={h.disclaimer} role="note">{ov().medical_disclaimer}</p>
        </>
      )}
    </Show>
  );
}
