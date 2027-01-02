import { createMemo, For, Show } from 'solid-js';
import { Choice, type ChoiceOption } from '../../Choice';
import { ComboBox } from '../../shell/ComboBox';
import { validDay, type Project, type Space, type Task } from './model';
import { priorityOptions, projectOptions, statusOptions } from './taskChoices';
import { SingleDateField } from '../../DateField';
import s from './tasks.module.css';

const fields = {
  status: 'ステータス',
  priority: '優先度',
  start_at: 'Start Date',
  end_at: 'Due Date',
  tag: 'タグ',
  project: 'プロジェクト',
  assignee: '担当者',
  title: 'タイトル',
} as const;
type Field = keyof typeof fields;
const fieldOptions: ChoiceOption[] = (Object.entries(fields) as [Field, string][]).map(([value, label]) => ({ value, label }));

const operators = {
  is: '一致',
  is_not: '一致しない',
  contains: '含む',
  not_contains: '含まない',
  on_or_after: '以降',
  on_or_before: '以前',
  on: '当日',
  is_set: '設定あり',
  is_not_set: '未設定',
} as const;
type Operator = keyof typeof operators;

const logicOptions: ChoiceOption[] = [
  { value: 'and', label: 'すべてに一致（AND）' },
  { value: 'or', label: 'いずれかに一致（OR）' },
];

export interface Rule { field: Field; op: Operator; value: string }
export interface Conditions { logic: 'and' | 'or'; rules: Rule[] }
export const emptyRules: Conditions = { logic: 'and', rules: [] };

function isDate(field: Field) { return field === 'start_at' || field === 'end_at'; }
function noValue(op: Operator) { return op === 'is_set' || op === 'is_not_set'; }
function supported(field: Field): Operator[] {
  if (field === 'status' || field === 'priority' || field === 'project') return ['is', 'is_not'];
  if (field === 'title') return ['contains', 'not_contains', 'is_set', 'is_not_set'];
  if (isDate(field)) return ['on_or_after', 'on_or_before', 'on', 'is_set', 'is_not_set'];
  return ['is', 'is_not', 'is_set', 'is_not_set'];
}
function defaultOp(field: Field): Operator {
  if (field === 'start_at') return 'on_or_after';
  if (field === 'end_at') return 'on_or_before';
  return supported(field)[0]!;
}
function operatorOptions(field: Field): ChoiceOption[] {
  return supported(field).map(value => ({ value, label: operators[value] }));
}
function textPlaceholder(field: Field): string {
  if (field === 'tag') return 'タグ名';
  if (field === 'assignee') return '担当者名';
  return 'キーワード';
}

function compare(task: Task, rule: Rule) {
  const { field, op } = rule;
  const query = rule.value.toLowerCase().trim();
  if (isDate(field)) {
    const raw = field === 'start_at' ?
      (task.effective_start_at ?? task.recurrence?.current_occurrence_start_at ?? task.recurrence?.next_occurrence_at ?? task.start_at) :
      (task.effective_end_at ?? task.recurrence?.current_occurrence_end_at ?? task.end_at);
    if (noValue(op)) return !!raw === (op === 'is_set');
    if (!raw) return false;
    const value = raw.slice(0, 10);
    if (!validDay(query)) return false;
    if (op === 'on_or_after') return value >= query;
    if (op === 'on_or_before') return value <= query;
    return value === query;
  }
  const values = field === 'tag' ? (task.tags ?? []).map(t => t.name) :
    field === 'assignee' ? (task.assignees ?? []).map(p => p.display_name || p.username || p.user_id || p.id || '') :
    field === 'project' ? [task.project_id, task.project_name] :
    field === 'status' ? [task.effective_status ?? task.status] : [task[field]];
  const norm = (value: string) => field === 'status' && value === 'todo' ? 'open' : value;
  const names = values.filter(Boolean).map(value => norm(value!.toLowerCase()));
  const expected = norm(query);
  if (noValue(op)) return !!names.length === (op === 'is_set');
  const found = op === 'contains' || op === 'not_contains' ? names.some(name => name.includes(expected)) : names.includes(expected);
  return op === 'is_not' || op === 'not_contains' ? !found : found;
}

export function activeRules(conditions: Conditions) {
  return conditions.rules.filter(rule => noValue(rule.op) || rule.value.trim() !== '');
}

export function serverFilter(conditions: Conditions) {
  const active = activeRules(conditions);
  const includesClosed = active.some(rule =>
    rule.field === 'status' && rule.op === 'is' && rule.value.trim().toLowerCase() === 'closed');
  if (!active.length) return { status: '', priority: '', clientOnly: false, includesClosed: false };
  if (conditions.logic !== 'and') return { status: '', priority: '', clientOnly: true, includesClosed };
  const statusRules = active.filter(rule => rule.field === 'status' && rule.op === 'is');
  const priorityRules = active.filter(rule => rule.field === 'priority' && rule.op === 'is');
  const status = statusRules.length === 1 ? statusRules[0]!.value : '';
  const priority = priorityRules.length === 1 ? priorityRules[0]!.value : '';
  const hoisted = (status ? 1 : 0) + (priority ? 1 : 0);
  return { status, priority, clientOnly: active.length > hoisted, includesClosed };
}

export function matchesRules(task: Task, conditions: Conditions) {
  const active = activeRules(conditions);
  if (!active.length) return true;
  return conditions.logic === 'and' ? active.every(rule => compare(task, rule)) :
    active.some(rule => compare(task, rule));
}

export function FilterRules(props: { value: Conditions; change: (next: Conditions) => void; projects: Project[]; spaces?: Space[] | undefined }) {
  let container!: HTMLDivElement;
  const projects = createMemo(() => projectOptions(props.projects, props.spaces));

  function set(index: number, value: Rule | null) {
    const rules = [...props.value.rules];
    if (value) rules[index] = value;
    else rules.splice(index, 1);
    props.change({ ...props.value, rules });
  }
  function focusValue(index: number) {
    queueMicrotask(() => {
      const row = container?.querySelectorAll<HTMLElement>('[data-filter-rule]')[index];
      row?.querySelector<HTMLElement>('[data-rule-value] button, [data-rule-value] input')?.focus({ preventScroll: true });
    });
  }
  function add(field: Field) {
    const index = props.value.rules.length;
    set(index, { field, op: defaultOp(field), value: '' });
    focusValue(index);
  }
  function changeField(field: Field, index: number) {
    set(index, { field, op: defaultOp(field), value: '' });
  }

  return <div class={s.rules} ref={container}>
    <Show when={props.value.rules.length > 1}>
      <div class={s.logicRow}>
        <span>条件の組み合わせ</span>
        <Choice label="条件の組み合わせ" value={props.value.logic} options={logicOptions}
          onChange={logic => props.change({ ...props.value, logic: logic === 'or' ? 'or' : 'and' })}/>
      </div>
    </Show>
    <For each={props.value.rules} keyed={false}>{(current, index) => {
      const rule = () => current();
      const update = (value: string) => set(index, { ...rule(), value });
      return <div class={s.rule} data-filter-rule="" data-has-value={noValue(rule().op) ? 'no' : 'yes'}>
        <Choice label={'項目 ' + (index + 1)} value={rule().field} options={fieldOptions}
          onChange={value => changeField(value as Field, index)}/>
        <Choice label={'比較 ' + (index + 1)} value={rule().op} options={operatorOptions(rule().field)}
          onChange={value => {
            const op = value as Operator;
            set(index, { ...rule(), op, value: noValue(op) ? '' : rule().value });
          }}/>
        <div class={s.ruleValue} data-rule-value="">
          <Show when={!noValue(rule().op)}>
            <Show when={rule().field === 'status'} fallback={
              <Show when={rule().field === 'priority'} fallback={
                <Show when={rule().field === 'project'} fallback={
                  <Show when={isDate(rule().field)} fallback={
                    <input aria-label={'値 ' + (index + 1)} type="text" value={rule().value}
                      placeholder={textPlaceholder(rule().field)} maxlength={200}
                      onInput={e => update(e.currentTarget.value)}/>
                  }>
                    <SingleDateField label={fields[rule().field]} ariaLabel={'値 ' + (index + 1)}
                      value={rule().value} onChange={update}/>
                  </Show>
                }>
                  <ComboBox label={'値 ' + (index + 1)} value={rule().value} placeholder="選択"
                    options={projects()} change={update}/>
                </Show>
              }>
                <Choice label={'値 ' + (index + 1)} value={rule().value} placeholder="選択"
                  options={priorityOptions} onChange={update}/>
              </Show>
            }>
              <Choice label={'値 ' + (index + 1)} value={rule().value} placeholder="選択"
                options={statusOptions} onChange={update}/>
            </Show>
          </Show>
        </div>
        <button type="button" class={s.ruleRemove} aria-label={'条件 ' + (index + 1) + ' を削除'}
          onClick={() => set(index, null)}>×</button>
      </div>;
    }}</For>
    <div class={s.addRule}>
      <Choice label="条件を追加" value="" placeholder="＋ 条件を追加" options={fieldOptions}
        onChange={value => { if (value) add(value as Field); }}/>
    </div>
  </div>;
}
