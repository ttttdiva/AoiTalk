import { createEffect, createSignal, For, Show } from 'solid-js';
import { healthApi, type VisitSummaryResponse } from './healthApi';
import h from './Health.module.css';

export function VisitSummaryPrint() {
  const [days, setDays] = createSignal(90);
  const [summary, setSummary] = createSignal<VisitSummaryResponse | null>(null);
  const [error, setError] = createSignal<string | null>(null);

  createEffect(
    () => days(),
    (d) => {
      setError(null);
      void healthApi
        .visitSummary(d)
        .then((res) => setSummary(res))
        .catch((err) => setError(err instanceof Error ? err.message : '受診用サマリーの取得に失敗しました。'));
    },
  );

  return (
    <section class={h.card} aria-label="受診前1ページサマリー">
      <div class={`${h.cardHeader} ${h.noPrint}`}>
        <h2 class={h.cardTitle}>受診前 1ページサマリー</h2>
        <div class={h.row}>
          <select value={String(days())} onChange={(e) => setDays(Number(e.currentTarget.value))}>
            <option value="30">直近30日</option>
            <option value="90">直近90日</option>
            <option value="180">直近180日</option>
            <option value="365">直近365日</option>
          </select>
          <button type="button" onClick={() => window.print()}>印刷 / PDF保存</button>
        </div>
      </div>

      <Show when={error()}>
        <p class={h.muted} role="alert">{error()}</p>
      </Show>

      <Show when={summary()} fallback={<p class={h.muted}>サマリーを作成中...</p>}>
        {(sm) => (
          <>
            <p class={h.muted}>
              作成日時: {sm().generated_at} / 対象期間: 直近{sm().window_days}日
            </p>

            <div class={h.grid2}>
              <div class={h.kpiCard}>
                <strong>最新健診・要注意 / 上昇傾向項目</strong>
                <Show
                  when={sm().abnormal_or_rising_series.length > 0}
                  fallback={<p class={h.muted}>要注意または連続上昇中の確認済み項目はありません。</p>}
                >
                  <div class={h.tableWrap}>
                    <table class={h.table}>
                      <thead>
                        <tr>
                          <th>項目</th>
                          <th>推移</th>
                          <th>最新判定</th>
                        </tr>
                      </thead>
                      <tbody>
                        <For each={sm().abnormal_or_rising_series}>
                          {(ser) => (
                            <tr>
                              <td>{ser.display_name}</td>
                              <td>{ser.points.map((p) => `${p.exam_date}:${p.raw_value}`).join(' → ')}</td>
                              <td>{ser.latest_flag}</td>
                            </tr>
                          )}
                        </For>
                      </tbody>
                    </table>
                  </div>
                </Show>
              </div>

              <div class={h.kpiCard}>
                <strong>服薬・予定</strong>
                <Show when={sm().medications.length > 0} fallback={<p class={h.muted}>服薬メモなし</p>}>
                  <For each={sm().medications}>
                    {(m) => <p style={{ margin: '2px 0' }}>{m.logged_date_jst}: {m.summary}</p>}
                  </For>
                </Show>
                <Show when={sm().upcoming_care_plans.length > 0}>
                  <For each={sm().upcoming_care_plans}>
                    {(p) => <p style={{ margin: '2px 0' }}>予定: {p.title} ({p.due_date || p.kind})</p>}
                  </For>
                </Show>
              </div>
            </div>

            <div class={h.grid2}>
              <div class={h.kpiCard}>
                <strong>症状・体調メモ</strong>
                <Show when={sm().recent_symptoms_and_notes.length > 0} fallback={<p class={h.muted}>記録なし</p>}>
                  <For each={sm().recent_symptoms_and_notes}>
                    {(log) => (
                      <p style={{ margin: '2px 0' }}>
                        {log.logged_date_jst} [{log.log_type}]: {log.summary}
                      </p>
                    )}
                  </For>
                </Show>
              </div>

              <div class={h.kpiCard}>
                <strong>家庭血圧・体重メモ</strong>
                <Show
                  when={sm().blood_pressure_logs.length > 0 || sm().weight_logs.length > 0}
                  fallback={<p class={h.muted}>記録なし</p>}
                >
                  <For each={sm().blood_pressure_logs}>
                    {(bp) => <p style={{ margin: '2px 0' }}>血圧 {bp.logged_date_jst}: {bp.summary}</p>}
                  </For>
                  <For each={sm().weight_logs}>
                    {(w) => <p style={{ margin: '2px 0' }}>体重 {w.logged_date_jst}: {w.summary}</p>}
                  </For>
                </Show>
              </div>
            </div>

            <p class={h.disclaimer} role="note">{sm().medical_disclaimer}</p>
          </>
        )}
      </Show>
    </section>
  );
}
