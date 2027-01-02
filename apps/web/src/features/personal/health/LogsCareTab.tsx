import { createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../../DateField';
import { healthApi, type HealthLogRecord, type HealthPlanRecord } from './healthApi';
import h from './Health.module.css';

const LOG_TYPES: ReadonlyArray<readonly [HealthLogRecord['log_type'], string]> = [
  ['condition', '体調メモ'],
  ['symptom', '症状'],
  ['blood_pressure', '血圧'],
  ['weight', '体重'],
  ['temperature', '体温'],
  ['medication', '服薬'],
  ['exercise', '運動'],
  ['alcohol', '飲酒'],
  ['note', 'メモ'],
];

const PLAN_KINDS: ReadonlyArray<readonly [HealthPlanRecord['kind'], string]> = [
  ['recheck', '再検査'],
  ['checkup', '定期健診'],
  ['clinic_visit', '通院'],
  ['dental', '歯科'],
  ['vaccination', '予防接種'],
  ['medication_refill', '処方補充'],
  ['goal', '健康目標'],
];

export function LogsCareTab(props: { onRefresh: () => void }) {
  const [logs, setLogs] = createSignal<HealthLogRecord[]>([]);
  const [plans, setPlans] = createSignal<HealthPlanRecord[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [message, setMessage] = createSignal<string | null>(null);

  const [logType, setLogType] = createSignal<HealthLogRecord['log_type']>('condition');
  const [logSummary, setLogSummary] = createSignal('');
  const [severity, setSeverity] = createSignal('');
  const [sysBp, setSysBp] = createSignal('');
  const [diaBp, setDiaBp] = createSignal('');
  const [weightKg, setWeightKg] = createSignal('');
  const [logNotes, setLogNotes] = createSignal('');

  const [planKind, setPlanKind] = createSignal<HealthPlanRecord['kind']>('recheck');
  const [planTitle, setPlanTitle] = createSignal('');
  const [dueDate, setDueDate] = createSignal('');
  const [targetValue, setTargetValue] = createSignal('');
  const [unit, setUnit] = createSignal('');

  async function loadAll() {
    try {
      const [lg, pl] = await Promise.all([
        healthApi.listLogs(),
        healthApi.listPlans(),
      ]);
      setLogs(lg.logs);
      setPlans(pl.plans);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '記録の読み込みに失敗しました。');
    }
  }

  onSettled(() => {
    void loadAll();
  });

  async function submitLog(e: SubmitEvent) {
    e.preventDefault();
    if (!logSummary().trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      const metrics: Record<string, unknown> = {};
      if (sysBp()) metrics.systolic_mmhg = Number(sysBp());
      if (diaBp()) metrics.diastolic_mmhg = Number(diaBp());
      if (weightKg()) metrics.weight_kg = Number(weightKg());
      await healthApi.createLog({
        log_type: logType(),
        summary: logSummary().trim(),
        severity: severity() ? Number(severity()) : null,
        metrics,
        notes: logNotes().trim(),
      });
      setLogSummary('');
      setSeverity('');
      setSysBp('');
      setDiaBp('');
      setWeightKg('');
      setLogNotes('');
      setMessage('体調・バイタルを記録しました。');
      await loadAll();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '記録の保存に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function deleteLog(id: string) {
    setBusy(true);
    try {
      await healthApi.deleteLog(id);
      await loadAll();
      props.onRefresh();
    } finally {
      setBusy(false);
    }
  }

  async function submitPlan(e: SubmitEvent) {
    e.preventDefault();
    if (!planTitle().trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.createPlan({
        kind: planKind(),
        title: planTitle().trim(),
        due_date: dueDate() || null,
        target_value: targetValue() ? Number(targetValue()) : null,
        unit: unit().trim(),
      });
      setPlanTitle('');
      setDueDate('');
      setTargetValue('');
      setUnit('');
      setMessage('目標・受診予定を登録しました。');
      await loadAll();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '予定の保存に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function togglePlanComplete(plan: HealthPlanRecord) {
    setBusy(true);
    try {
      await healthApi.updatePlan(plan.id, {
        status: plan.status === 'completed' ? 'active' : 'completed',
      });
      await loadAll();
      props.onRefresh();
    } finally {
      setBusy(false);
    }
  }

  async function createTask(planId: string) {
    setBusy(true);
    setMessage(null);
    try {
      const res = await healthApi.createPlanTask(planId);
      setMessage(res.created ? `タスク「${res.title}」を作成しました。` : `既存タスク「${res.title}」と連携済みです。`);
      await loadAll();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'タスク作成に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function deletePlan(id: string) {
    setBusy(true);
    try {
      await healthApi.deletePlan(id);
      await loadAll();
      props.onRefresh();
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Show when={message()}>
        <p class={h.muted} role="status">{message()}</p>
      </Show>

      <div class={h.grid2}>
        <section class={h.card} aria-label="体調・バイタルの記録">
          <h2 class={h.cardTitle}>体調・バイタルを記録</h2>
          <form class={h.formGrid} onSubmit={(e) => void submitLog(e)}>
            <label class={h.field}>
              <span>区分</span>
              <select value={logType()} onChange={(e) => setLogType(e.currentTarget.value as HealthLogRecord['log_type'])}>
                <For each={LOG_TYPES}>{([v, l]) => <option value={v}>{l}</option>}</For>
              </select>
            </label>
            <label class={h.field}>
              <span>内容（一言）</span>
              <input type="text" value={logSummary()} required placeholder="例: 朝から軽い頭痛 / 血圧測定" onInput={(e) => setLogSummary(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>つらさ (1〜5)</span>
              <input type="number" min="1" max="5" value={severity()} onInput={(e) => setSeverity(e.currentTarget.value)} />
            </label>
            <Show when={logType() === 'blood_pressure'}>
              <label class={h.field}>
                <span>収縮期 (上)</span>
                <input type="number" value={sysBp()} onInput={(e) => setSysBp(e.currentTarget.value)} />
              </label>
              <label class={h.field}>
                <span>拡張期 (下)</span>
                <input type="number" value={diaBp()} onInput={(e) => setDiaBp(e.currentTarget.value)} />
              </label>
            </Show>
            <Show when={logType() === 'weight'}>
              <label class={h.field}>
                <span>体重 (kg)</span>
                <input type="number" step="0.1" value={weightKg()} onInput={(e) => setWeightKg(e.currentTarget.value)} />
              </label>
            </Show>
            <label class={h.field}>
              <span>補足メモ</span>
              <input type="text" value={logNotes()} onInput={(e) => setLogNotes(e.currentTarget.value)} />
            </label>
            <button type="submit" disabled={busy()}>記録する</button>
          </form>

          <div>
            <For each={logs()}>
              {(log) => (
                <div class={h.listItem}>
                  <div class={h.between}>
                    <div>
                      <strong>{log.summary}</strong>
                      <div class={h.row}>
                        <span class={h.badge}>{log.logged_date_jst}</span>
                        <span class={h.badge}>{log.log_type}</span>
                        <Show when={log.severity !== null}>
                          <span class={h.badge}>強さ {log.severity}/5</span>
                        </Show>
                      </div>
                    </div>
                    <button type="button" class={h.dangerBtn} disabled={busy()} onClick={() => void deleteLog(log.id)}>
                      削除
                    </button>
                  </div>
                </div>
              )}
            </For>
          </div>
        </section>

        <section class={h.card} aria-label="目標・受診予定の管理">
          <h2 class={h.cardTitle}>目標・受診・ケア予定</h2>
          <form class={h.formGrid} onSubmit={(e) => void submitPlan(e)}>
            <label class={h.field}>
              <span>種別</span>
              <select value={planKind()} onChange={(e) => setPlanKind(e.currentTarget.value as HealthPlanRecord['kind'])}>
                <For each={PLAN_KINDS}>{([v, l]) => <option value={v}>{l}</option>}</For>
              </select>
            </label>
            <label class={h.field}>
              <span>タイトル</span>
              <input type="text" value={planTitle()} required placeholder="例: 脂質再検査 / 1日8000歩" onInput={(e) => setPlanTitle(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>期限日</span>
              <SingleDateField label="期限日" value={dueDate()} onChange={setDueDate} />
            </label>
            <label class={h.field}>
              <span>目標値（任意）</span>
              <input type="number" step="any" value={targetValue()} onInput={(e) => setTargetValue(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>単位</span>
              <input type="text" value={unit()} placeholder="歩 / kg / 時間" onInput={(e) => setUnit(e.currentTarget.value)} />
            </label>
            <button type="submit" disabled={busy()}>追加する</button>
          </form>

          <div>
            <For each={plans()}>
              {(plan) => (
                <div class={h.listItem}>
                  <div class={h.between}>
                    <div>
                      <strong>{plan.title}</strong>
                      <div class={h.row}>
                        <span class={h.badge}>{plan.kind}</span>
                        <span class={plan.status === 'completed' ? `${h.badge} ${h.badgeAccent}` : h.badge}>
                          {plan.status}
                        </span>
                        <Show when={plan.due_date}>
                          <span class={h.badge}>期限 {plan.due_date}</span>
                        </Show>
                      </div>
                    </div>
                    <div class={h.row}>
                      <Show
                        when={!plan.linked_task_id}
                        fallback={<span class={`${h.badge} ${h.badgeAccent}`}>タスク連携済み</span>}
                      >
                        <button type="button" disabled={busy()} onClick={() => void createTask(plan.id)}>
                          タスク作成
                        </button>
                      </Show>
                      <button type="button" disabled={busy()} onClick={() => void togglePlanComplete(plan)}>
                        {plan.status === 'completed' ? '再開' : '完了'}
                      </button>
                      <button type="button" class={h.dangerBtn} disabled={busy()} onClick={() => void deletePlan(plan.id)}>
                        削除
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </For>
          </div>
        </section>
      </div>
    </>
  );
}
