import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, json } from '../../platform';
import { SingleDateField } from '../../DateField';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { FetchState } from './Controls';
import { statusOptions } from './taskChoices';
import { taskOperation, useCommand, type Load } from './data';
import { taskSnapshot } from './listActions';
import { saveSchedule, scheduleModes } from './Occurrences';
import { pathId, scheduleStamp, writable, type Occurrence, type Schedule, type Task, type TaskDetail, type Workspace } from './model';
import type { PreviewRule } from './recurrencePreview';
import css from './TaskDates.module.css';

export type RecurrenceDraft = components['schemas']['TaskRecurrencePayload'];
export type RecurrenceRule = RecurrenceDraft & { task_id: string; rrule: string; updated_at: string };
export type AnyRule = Partial<RecurrenceDraft> & { task_id?: string; updated_at?: string };

const frequency: Record<string, string> = { DAILY: '毎日', WEEKLY: '毎週', MONTHLY: '毎月', YEARLY: '毎年' };
const baseFrequencyOptions = Object.entries(frequency).map(([value, label]) => ({ value, label }));
const allFrequencyOptions = [...baseFrequencyOptions, { value: 'custom', label: 'カスタム' }];
const triggerOptions = statusOptions.map(option => ({ ...option, label: option.label + 'になった時' }));
const weekdays = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'] as const;
const weekdayChars = '月火水木金土日';
const fields = ['start_at', 'end_at'] as const;

const endClause = /^\s*(?:COUNT|UNTIL)\s*=/i;
const conflict = '終了回数と終了日はどちらか一方だけ指定してください。';

export function validateRuleEnd(raw: string) {
  const endings = raw.split(';').filter(part => endClause.test(part));
  if (endings.length > 1) throw new ApiError(400, conflict);
  return endings[0];
}

// Unknown RRULE extensions remain editable as written. Never flatten a custom
// rule into the closest preset when only a notification/skip option changed.
export function parseRule(rule: Partial<RecurrenceDraft> | null | undefined) {
  const original = rule?.rrule || 'FREQ=WEEKLY';
  const parts = Object.fromEntries(original.split(';').map(pair => {
    const [key, value] = pair.split('=');
    return [key?.trim().toUpperCase(), value?.trim()];
  })) as Record<string, string>;
  const days = parts.BYDAY?.split(',').map(d => d.trim().toUpperCase()).filter(Boolean) ?? [];
  const simple = parts.FREQ && Object.hasOwn(frequency, parts.FREQ) &&
    Object.keys(parts).every(key => ['FREQ', 'INTERVAL', 'BYDAY', 'COUNT', 'UNTIL'].includes(key)) &&
    (!days.length || (parts.FREQ === 'WEEKLY' && days.every(day => (weekdays as readonly string[]).includes(day))));
  return {
    original,
    freq: simple ? parts.FREQ! : 'custom',
    interval: parts.INTERVAL || '1',
    days,
    bounded: !!(parts.COUNT || parts.UNTIL || rule?.recur_forever === false),
    count: rule?.end_count?.toString() || parts.COUNT || '',
    until: rule?.end_date?.slice(0, 10) || parts.UNTIL?.replace(/^(\d{4})(\d\d)(\d\d).*$/, '$1-$2-$3') || '',
  };
}

export function recurrenceLabel(rrule: string | undefined, recurring: boolean) {
  if (!rrule) return recurring ? '設定あり' : 'なし';
  const { freq, interval, days } = parseRule({ rrule });
  const base = frequency[freq];
  if (!base) return 'カスタム';
  const dayText = freq === 'WEEKLY' && days.length
    ? weekdays.map((day, i) => days.includes(day) ? weekdayChars[i] : '').filter(Boolean).join('・')
    : '';
  if (interval === '1') return dayText ? `${base} ${dayText}` : base;
  const unit = ({ DAILY: '日', WEEKLY: '週', MONTHLY: 'か月', YEARLY: '年' } as Record<string, string>)[freq] ?? '';
  const period = `${interval}${unit}ごと`;
  return dayText ? `${period} ${dayText}` : period;
}

function occurrenceStart(task: Task) {
  return task.recurrence?.current_occurrence_start_at || task.recurrence?.next_occurrence_at;
}

type Props = {
  ctx: Workspace;
  task: Task;
  occurrence?: Occurrence | undefined;
  initialSchedule: Schedule;
  hasSeries: boolean;
  rule: AnyRule | null | undefined;
  ruleQuery?: Load<RecurrenceRule | null> | undefined;
  scheduleChanged: boolean;
  mode: 'single' | 'future';
  setMode: (mode: 'single' | 'future') => void;
  resolveSchedule: () => Schedule | null;
  registerPreview: (accessor: (() => PreviewRule | undefined) | undefined) => void;
  onScheduleSaved: () => void;
  done: () => void;
  back: () => void;
  disabled: boolean;
  saving: (busy: boolean) => void;
  draft?: { value: RecurrenceDraft | null; save: (rule: RecurrenceDraft | null, nextSchedule?: Schedule) => void } | undefined;
};

export function TaskRecurrence(props: Props) {
  const path = () => props.draft ? '' : '/api/tasks/' + pathId(props.task.id) + '/recurrence';
  const ready = () => props.draft ? true : (props.rule !== undefined && !props.ruleQuery?.busy());
  return <div class={css.repeatPane}>
    <div class={css.repeatHead}>
      <button type="button" class={css.repeatBack} disabled={props.disabled} title="日時に戻る" onClick={() => props.back()}>
        <span aria-hidden="true">‹</span>
        <Icon name="repeat"/>
        <span>繰り返し</span>
      </button>
    </div>
    <Show when={!props.draft && props.ruleQuery}>{query => <FetchState query={query()}/>}</Show>
    <Show when={ready()}>
      <RuleFields {...props} path={path()} rule={props.rule ?? null}/>
    </Show>
  </div>;
}

function RuleFields(props: Props & { path: string; rule: AnyRule | null }) {
  const initial = createMemo(() => parseRule(props.rule));
  const [freq, setFreq] = createSignal(() => initial().freq);
  const [intervalText, setIntervalText] = createSignal(() => initial().interval);
  const [customText, setCustomText] = createSignal(() => initial().original);
  const [trigger, setTrigger] = createSignal(() => props.rule?.trigger_status ?? 'closed');
  const [reset, setReset] = createSignal(() => props.rule?.reset_status_to ?? 'open');
  const [days, setDays] = createSignal(() => initial().days);
  const [forever, setForever] = createSignal(() => !initial().bounded);
  const [countText, setCountText] = createSignal(() => initial().count);
  const [untilText, setUntilText] = createSignal(() => initial().until);
  const [weekend, setWeekend] = createSignal(() => !!props.rule?.skip_weekend);
  const [holiday, setHoliday] = createSignal(() => !!props.rule?.skip_holiday);
  const [shift, setShift] = createSignal(() => props.rule?.skip_mode !== 'omit');
  const [createNew, setCreateNew] = createSignal(() => !!props.rule?.create_new);
  const [remove, setRemove] = createSignal(false);

  const freqOptions = createMemo(() => initial().freq === 'custom' ? allFrequencyOptions : baseFrequencyOptions);
  const skipWeekend = () => freq() !== 'WEEKLY' || !days().length;
  const write = useCommand(() => props.ctx);
  const commit = taskOperation();

  // Track a schedule write that succeeded right before a recurrence PUT failure,
  // so retrying Save checks conflict against the new version and skips re-writing the schedule.
  let savedSchedule: { schedule: Schedule; updatedAt: string } | undefined;

  function buildPayload(strict: boolean): RecurrenceDraft {
    const rawInterval = intervalText().trim();
    const intervalNum = Number(rawInterval);
    if (freq() !== 'custom') {
      if (strict && (!rawInterval || !Number.isInteger(intervalNum) || intervalNum < 1)) {
        throw new ApiError(400, '間隔を1以上の整数で指定してください。');
      }
    }
    const interval = (!rawInterval || !Number.isInteger(intervalNum) || intervalNum < 1) ? '1' : String(intervalNum);

    const rawCount = countText().trim();
    const parsedCount = rawCount ? Number(rawCount) : null;
    if (strict && !forever() && parsedCount !== null && (!Number.isSafeInteger(parsedCount) || parsedCount < 1)) {
      throw new ApiError(400, '終了回数を正の整数で指定してください。');
    }
    let count: number | null = forever() ? null : (parsedCount && Number.isSafeInteger(parsedCount) && parsedCount >= 1 ? parsedCount : null);
    let end: string | null = forever() ? null : (untilText().trim() || null);
    if (count && end) {
      if (strict) throw new ApiError(400, conflict);
    }
    if (strict && !forever() && !count && !end) {
      throw new ApiError(400, '終了回数か終了日を指定してください。');
    }

    const raw = customText().trim();
    const sameEnd = forever() === !initial().bounded && (forever() ||
      (count === (Number(initial().count) || null) && end === (initial().until || null)));
    const preserve = sameEnd && freq() === initial().freq && interval === initial().interval &&
      days().join(',') === initial().days.join(',');
    const custom = freq() === 'custom';
    const orderedDays = weekdays.filter(w => days().includes(w));
    const parts = custom ? raw.split(';').filter(part => !endClause.test(part)) : [
      'FREQ=' + freq(),
      interval !== '1' && 'INTERVAL=' + interval,
      freq() === 'WEEKLY' && orderedDays.length > 0 && 'BYDAY=' + orderedDays.join(','),
    ];
    if (!parts.some(Boolean)) {
      if (strict) throw new ApiError(400, '繰り返し規則を入力してください。');
    }

    // Frequency-only edits must preserve the exact UNTIL instant and UTC suffix.
    // A boundary stored only in the separate scheduler fields stays there.
    const boundary = sameEnd
      ? (strict ? validateRuleEnd(initial().original) : initial().original.split(';').find(part => endClause.test(part)))
      : count ? 'COUNT=' + count : end && 'UNTIL=' + end.replaceAll('-', '') + 'T235959';
    const recurrence = custom && sameEnd ? raw : preserve ? initial().original :
      [...parts, boundary].filter(Boolean).join(';');

    const ending = strict
      ? validateRuleEnd(recurrence)
      : recurrence.split(';').find(part => endClause.test(part));

    // A direct RRULE edit can also change the boundary. Keep its original
    // spelling and synchronize the separate fields used by the scheduler.
    const rawChanged = custom && sameEnd && raw !== initial().original &&
      ending !== initial().original.split(';').find(part => endClause.test(part));
    if (rawChanged) {
      const value = ending?.split('=')[1]?.trim();
      count = ending && /^\s*COUNT/i.test(ending) ? Number(value) : null;
      end = ending && /^\s*UNTIL/i.test(ending) && value ? value.replace(/^(\d{4})(\d\d)(\d\d).*$/, '$1-$2-$3') : null;
      if (strict && ending && !end && (!Number.isSafeInteger(count) || !count || count < 1)) {
        throw new ApiError(400, '終了回数を正の整数で指定してください。');
      }
    }

    return {
      rrule: recurrence,
      trigger_status: trigger(),
      reset_status_to: reset(),
      create_new: createNew(),
      ...((!props.rule || !sameEnd || rawChanged) && {
        recur_forever: !count && !end,
        end_count: count,
        end_date: end && end + 'T23:59:59',
      }),
      skip_weekend: skipWeekend() && weekend(),
      skip_holiday: holiday(),
      skip_mode: shift() ? 'shift_forward' : 'omit',
      ...((!props.rule || props.draft) && { timezone: props.rule?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone }),
    };
  }

  const previewRule = createMemo<PreviewRule | undefined>(() => {
    try {
      const p = buildPayload(false);
      if (!p.rrule) return undefined;
      const hasEndOverride = 'recur_forever' in p;
      return {
        rrule: p.rrule,
        recur_forever: hasEndOverride ? (p.recur_forever ?? null) : (props.rule?.recur_forever ?? null),
        end_count: hasEndOverride ? (p.end_count ?? null) : (props.rule?.end_count ?? null),
        end_date: hasEndOverride ? (p.end_date ?? null) : (props.rule?.end_date ?? null),
        skip_weekend: p.skip_weekend ?? null,
        skip_holiday: p.skip_holiday ?? null,
        skip_mode: p.skip_mode ?? null,
      };
    } catch {
      return undefined;
    }
  });

  onSettled(() => {
    props.registerPreview(previewRule);
    return () => props.registerPreview(undefined);
  });

  function sameSchedule(a: Schedule, b: Schedule) {
    return a.all_day === b.all_day &&
      scheduleStamp(a.start_at, a.all_day) === scheduleStamp(b.start_at, b.all_day) &&
      scheduleStamp(a.end_at, a.all_day) === scheduleStamp(b.end_at, b.all_day);
  }

  function scheduleDiff(before: Schedule, next: Schedule) {
    const changes: Record<string, unknown> = {};
    if (before.all_day !== next.all_day) changes.all_day = next.all_day;
    for (const field of fields) {
      if (before.all_day !== next.all_day ||
          scheduleStamp(before[field], before.all_day) !== scheduleStamp(next[field], next.all_day)) {
        changes[field] = next[field];
      }
    }
    return changes;
  }

  function save(deleting = false) {
    if (write.busy() || props.disabled || !writable(props.ctx, props.task.project_id)) return;
    if (props.draft) {
      const draft = props.draft;
      void write.createRequest(async () => {
        if (deleting) {
          draft.save(null);
          return;
        }
        const body = buildPayload(true);
        const nextSchedule = props.resolveSchedule();
        if (!nextSchedule) return 'abort';
        draft.save(body, nextSchedule);
      }, status => { if (status !== 'abort') props.done(); });
      return;
    }

    if (!deleting) {
      const checkSchedule = props.resolveSchedule();
      if (!checkSchedule) return;
      props.saving(true);
      void write.createRequest(async () => {
        const body = buildPayload(true);
        const taskForSnapshot = savedSchedule
          ? { ...props.task, updated_at: savedSchedule.updatedAt }
          : props.task;
        const source = await taskSnapshot(taskForSnapshot);
        const latest = source.recurrence_rule as RecurrenceRule | null | undefined;
        if ((props.rule && (!props.rule.updated_at || props.rule.task_id !== source.id || latest?.updated_at !== props.rule.updated_at)) ||
            (!props.rule && latest)) {
          throw new ApiError(409, '繰り返し設定が更新されました。日時欄を開き直してください。');
        }

        let scheduleJustSaved = false;
        const alreadySavedSame = savedSchedule && sameSchedule(savedSchedule.schedule, checkSchedule);

        if (!props.hasSeries) {
          const before: Schedule = { start_at: source.start_at, end_at: source.end_at, all_day: source.all_day };
          const changes = scheduleDiff(before, checkSchedule);
          if (!alreadySavedSame && Object.keys(changes).length > 0) {
            const result = await commit({
              action: 'update',
              task_id: source.id,
              expected_updated_at: source.updated_at,
              changes,
            });
            const nextUpdatedAt = (typeof result.updated_at === 'string' && result.updated_at)
              || (await api<TaskDetail>('/api/tasks/' + pathId(source.id), { cache: 'no-store' }).catch(() => null))?.updated_at
              || source.updated_at;
            savedSchedule = { schedule: checkSchedule, updatedAt: nextUpdatedAt };
            scheduleJustSaved = true;
            props.onScheduleSaved();
          } else if (!alreadySavedSame && (!source.start_at || !source.end_at || (!source.all_day && source.start_at === source.end_at))) {
            throw new ApiError(400, '先にStart DateとDue Dateを指定して日程を保存してください。');
          }
        } else if (props.scheduleChanged && !alreadySavedSame) {
          const before = props.initialSchedule;
          const changes = scheduleDiff(before, checkSchedule);
          if (Object.keys(changes).length > 0) {
            const occ = props.occurrence;
            if (occ) {
              await saveSchedule(occ, {
                start_at: changes.start_at ?? occ.start_at,
                end_at: changes.end_at ?? occ.end_at,
                all_day: checkSchedule.all_day,
                mode: props.mode,
                original_start_at: occ.original_start_at ?? occ.start_at,
              }, commit);
            } else {
              const active = occurrenceStart(props.task);
              if (!active || occurrenceStart(source) !== active) {
                throw new ApiError(409, '対象の予定が変わりました。一覧を更新してください。');
              }
              const rows = source.occurrences.filter(row => row.task_id === props.task.id && row.source_kind !== 'recurrence_skip' &&
                row.start_at === active && row.start_at === before.start_at && row.end_at === before.end_at && row.all_day === before.all_day);
              const row = rows[0];
              if (!row || rows.length !== 1) {
                throw new ApiError(409, '対象の予定を特定できません。一覧を更新してください。');
              }
              await saveSchedule(row, {
                start_at: changes.start_at ?? row.start_at,
                end_at: changes.end_at ?? row.end_at,
                all_day: checkSchedule.all_day,
                mode: props.mode,
                original_start_at: row.original_start_at ?? row.start_at,
              }, commit);
            }
            const refreshed = await api<TaskDetail>('/api/tasks/' + pathId(source.id), { cache: 'no-store' }).catch(() => null);
            savedSchedule = { schedule: checkSchedule, updatedAt: refreshed?.updated_at ?? source.updated_at };
            scheduleJustSaved = true;
            props.onScheduleSaved();
          }
        }

        try {
          const saved = await api<RecurrenceRule>(props.path, json('PUT', body));
          if (saved.task_id !== source.id || saved.rrule !== body.rrule) {
            throw new ApiError(502, '保存結果を確認できません。');
          }
        } catch (err) {
          if (scheduleJustSaved) {
            throw new ApiError(
              err instanceof ApiError ? err.status : 500,
              '日程は保存しました。繰り返しは保存できませんでした。',
            );
          }
          throw err;
        }
      }, props.done).finally(() => props.saving(false));
      return;
    }

    props.saving(true);
    void write.createRequest(async () => {
      const taskForSnapshot = savedSchedule
        ? { ...props.task, updated_at: savedSchedule.updatedAt }
        : props.task;
      const source = await taskSnapshot(taskForSnapshot);
      const latest = source.recurrence_rule as RecurrenceRule | null | undefined;
      if ((props.rule && (!props.rule.updated_at || props.rule.task_id !== source.id || latest?.updated_at !== props.rule.updated_at)) ||
          (!props.rule && latest)) {
        throw new ApiError(409, '繰り返し設定が更新されました。日時欄を開き直してください。');
      }
      const removed = await api<{ success: boolean }>(props.path, { method: 'DELETE' });
      if (!removed.success) throw new ApiError(502, '解除結果を確認できません。');
    }, props.done).finally(() => props.saving(false));
  }

  return <form class={css.repeatForm} onSubmit={event => { event.preventDefault(); save(); }}>
    <fieldset class={css.repeatFieldset} disabled={write.busy() || props.disabled}>
      <div class={css.repeatScroll}>
        <div class={css.freqRow}>
          <Choice label="繰り返し頻度" value={freq()} options={freqOptions()} onChange={setFreq} class={css.freqChoice}/>
          <Show when={freq() !== 'custom'}>
            <input type="number" min="1" max="99" aria-label="間隔" title="間隔" class={css.intervalInput}
              value={intervalText()} onInput={e => setIntervalText(e.currentTarget.value)}/>
          </Show>
        </div>
        <Show when={freq() === 'custom'}>
          <input aria-label="繰り返し規則" class={css.customInput} required maxlength={2048}
            value={customText()} onInput={e => setCustomText(e.currentTarget.value)}/>
        </Show>

        <Show when={freq() === 'WEEKLY'}>
          <div class={css.weekdays}>
            <For each={weekdays}>{(day, index) =>
              <button type="button" aria-pressed={days().includes(day) ? 'true' : 'false'}
                onClick={() => setDays(prev => {
                  const next = prev.includes(day) ? prev.filter(d => d !== day) : [...prev, day];
                  return weekdays.filter(w => next.includes(w));
                })}>
                {weekdayChars[index()]}
              </button>}
            </For>
          </div>
        </Show>

        <div class={css.checkGroup}>
          <Show when={skipWeekend()}>
            <label class={css.check}>
              <input type="checkbox" checked={weekend()} onChange={e => setWeekend(e.currentTarget.checked)}/>
              <span>土日をスキップ</span>
            </label>
          </Show>
          <label class={css.check}>
            <input type="checkbox" checked={holiday()} onChange={e => setHoliday(e.currentTarget.checked)}/>
            <span>祝日をスキップ（土日は含まない）</span>
          </label>
          <Show when={(weekend() && skipWeekend()) || holiday()}>
            <label class={css.check}>
              <input type="checkbox" checked={shift()} onChange={e => setShift(e.currentTarget.checked)}/>
              <span>該当日に当たった回を次の平日にずらす</span>
            </label>
          </Show>
        </div>

        <div class={css.divider}/>

        <div class={css.fieldGroup}>
          <span class={css.fieldLabel}>トリガー</span>
          <Choice label="トリガー" options={triggerOptions} value={trigger()} onChange={setTrigger} class={css.fullChoice}/>
        </div>
        <div class={css.fieldGroup}>
          <span class={css.fieldLabel}>次回の状態</span>
          <Choice label="次回の状態" options={statusOptions} value={reset()} onChange={setReset} class={css.fullChoice}/>
        </div>

        <div class={css.checkGroup}>
          <label class={css.check}>
            <input type="checkbox" checked={createNew()} onChange={e => setCreateNew(e.currentTarget.checked)}/>
            <span>新しいタスクを作成</span>
          </label>
          <label class={css.check}>
            <input type="checkbox" checked={forever()} onChange={e => setForever(e.currentTarget.checked)}/>
            <span>永続的に繰り返す</span>
          </label>
        </div>

        <Show when={!forever()}>
          <div class={css.endGroup}>
            <div class={css.endCountRow}>
              <input type="number" min="1" max="999" aria-label="回数" placeholder="∞" class={css.countInput}
                value={countText()} onInput={e => {
                  const v = e.currentTarget.value;
                  setCountText(v);
                  if (v.trim()) setUntilText('');
                }}/>
              <span>回</span>
            </div>
            <SingleDateField label="終了日" value={untilText()} disabled={props.disabled}
              onChange={v => {
                setUntilText(v);
                if (v) setCountText('');
              }}/>
          </div>
        </Show>

        <Show when={props.hasSeries && props.scheduleChanged}>
          <div class={css.fieldGroup}>
            <span class={css.fieldLabel}>日程の変更範囲</span>
            <Choice label="日程の変更範囲" value={props.mode} disabled={write.busy() || props.disabled}
              options={scheduleModes} onChange={value => props.setMode(value === 'future' ? 'future' : 'single')} class={css.fullChoice}/>
          </div>
        </Show>

        <Show when={write.error()}><p role="alert" class={css.repeatError}>{write.error()}</p></Show>
      </div>

      <div class={css.repeatFoot}>
        <Show when={remove()} fallback={
          <div class={css.repeatActions}>
            <Show when={props.rule} fallback={<span/>}>
              <button type="button" class={css.remove} onClick={() => setRemove(true)}>解除</button>
            </Show>
            <button type="submit" class="primary">{write.busy() ? '保存中…' : '保存'}</button>
          </div>
        }>
          <div class={css.removeConfirm}>
            <p>今後の予定も再計算されます。</p>
            <div class={css.removeActions}>
              <button type="button" onClick={() => setRemove(false)}>取消</button>
              <button type="button" class={css.remove} onClick={() => save(true)}>解除する</button>
            </div>
          </div>
        </Show>
      </div>
    </fieldset>
  </form>;
}
