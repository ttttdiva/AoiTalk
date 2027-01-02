import { createMemo, createSignal, For, Show } from 'solid-js';

import { modelLabel as choiceLabel } from '../../modelAvailability';
import { SingleDateField } from '../../../DateField';
import { api, ApiError, json, type ScreenProps } from '../../../platform';
import { action, type createQuery } from '../../operations/async';
import type { Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Chip, Labeled, Section, Select } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import { labelOf, modelLabel, entries, prioritisable, roleTitle, routeName, type Rule, type Team } from './settingsModels';
import { createKept } from './kept';

const path = '/api/model-priorities';
export const rulesPath = path;
export type Rules = ReturnType<typeof createQuery<Schema['ModelPriorityListResponse']>>;
const targets = ['design', 'coding', 'research', 'worker', 'review', 'secretary', 'librarian', 'aux'] as const;
type Until = 'reset' | 'today' | 'date';
const untils = [['reset', '次のリセットまで'], ['today', '今日の24:00まで'], ['date', '日時を指定']] as const satisfies readonly (readonly [Until, string])[];

export function deadline(until: Until, date: string, now = new Date()): { until_reset: true } | { expires_at: string } {
  if (until === 'reset') return { until_reset: true };
  const end = until === 'today' ? new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1) : new Date(date);
  if (!(+end > +now)) throw new ApiError(422, '期限には、これから先の日時を指定してください。');
  if (+end > +now + 31 * 86_400_000) throw new ApiError(422, '期限は31日先まで指定できます。');
  return { expires_at: end.toISOString() };
}

/** 期間限定の優先と回避。役割を開いている時はモデルを、モデルを開いている時は役割を選ぶ。 */
export function TemporaryRules(props: { screen: ScreenProps; team: Team; rules: Rules; role?: string; model?: string; changed: () => void }) {
  const [open, setOpen] = createSignal(false);
  const [removing, setRemoving] = createSignal('');
  const work = action();
  const byLedger = createMemo(() => new Map(props.team.model_ledger.map(row => [row.id, row])));
  const list = createMemo(() => (props.rules.data()?.rules ?? []).filter(rule => props.role ? rule.use === props.role : byLedger().get(rule.ledger_id)?.model_id === props.model));
  function remove(rule: Rule) {
    if (!props.screen.online) return;
    setRemoving(rule.id);
    function removed(result: Schema['ModelPriorityDeleteResponse']) {
      if (!result.deleted) work.setError('解除を確認できませんでした。');
      void props.rules.reload();
      props.changed();
    }
    void work.run(() => api<Schema['ModelPriorityDeleteResponse']>(path + '/' + encodeURIComponent(rule.id), { method: 'DELETE' }), removed);
  }
  return <Show when={props.role !== 'desk'}>
    <Section title="期間限定の優先">
      <ReadState busy={props.rules.busy()} error={props.rules.error()} retry={() => void props.rules.reload()} present={!!props.rules.data()} />
      <For each={list()} keyed={rule => rule.id}>{rule => <div class={css.f}>
        <div><b>{modelLabel(props.team, byLedger().get(rule().ledger_id)?.model_id ?? rule().ledger_id)}を{rule().direction === 'prefer' ? '優先' : '回避'}</b>
          <span>{[roleTitle(rule().use), byLedger().get(rule().ledger_id) && routeName(byLedger().get(rule().ledger_id)!, props.team.model_ledger.filter(row => row.model_id === byLedger().get(rule().ledger_id)!.model_id)),
            rule().deadline_label, rule().rank && rule().rank! > 1 && rule().rank + '番目', rule().effort && '推論強度 ' + rule().effort, rule().reason].filter(Boolean).join(' · ')}</span>
          <Show when={!rule().ledger_enabled}><span class={css.wt}>無効になっています</span></Show></div>
        <button type="button" class={css.btn} disabled={!props.screen.online || work.busy()} onClick={() => remove(rule())}>{work.busy() && removing() === rule().id ? '解除中…' : '解除'}</button>
      </div>}</For>
      <ActionState state={work} />
      <Show when={open()} fallback={<button type="button" class={css.btn} disabled={!props.screen.online || !props.rules.data()} onClick={() => setOpen(true)}>期間限定の優先を追加</button>}>
        <RuleForm {...props} close={() => setOpen(false)} />
      </Show>
    </Section>
  </Show>;
}

function RuleForm(props: { screen: ScreenProps; team: Team; rules: Rules; role?: string; model?: string; changed: () => void; close: () => void }) {
  const kept = createKept(() => props.screen, () => 'rule:' + (props.role ?? '') + ':' + (props.model ?? ''), () => ({
    model: '', route: '', uses: [] as string[], direction: 'prefer' as 'prefer' | 'avoid', until: 'reset' as Until, date: '', rank: '1', effort: '', reason: '',
  }));
  const [model, setModel] = kept.field('model'), [route, setRoute] = kept.field('route'), [uses, setUses] = kept.field('uses');
  const [direction, setDirection] = kept.field('direction'), [until, setUntil] = kept.field('until'), [date, setDate] = kept.field('date');
  const [rank, setRank] = kept.field('rank'), [effort, setEffort] = kept.field('effort'), [reason, setReason] = kept.field('reason');
  const work = action();
  const pickable = createMemo(() => (props.role ? prioritisable(props.team, props.role) : props.team.model_ledger.filter(row => row.model_id === props.model))
    .filter(row => !row.disabled_by || row.id === route() || row.model_id === model()));
  const models = createMemo(() => { const ids = new Set(pickable().map(row => row.model_id)); return entries(props.team).filter(entry => ids.has(entry.id)); });
  const chosenModel = () => props.model ?? (model() || models()[0]?.id || '');
  const routes = createMemo(() => pickable().filter(row => row.model_id === chosenModel() && (!row.disabled_by || row.id === route())));
  const chosenRoute = () => route() ? routes().find(row => row.id === route()) : routes()[0];
  const free = (use: string) => { const row = chosenRoute(); return use === 'aux' || !!row && prioritisable(props.team, use).some(other => other.id === row.id); };
  const picked = () => props.role ? [props.role] : uses().filter(free);
  function save() {
    const row = chosenRoute();
    if (!row || row.disabled_by || !props.screen.online) return;
    async function send() {
      if (!picked().length) throw new ApiError(422, '役割を選択してください。');
      const place = Number(rank());
      if (direction() === 'prefer' && !(Number.isInteger(place) && place >= 1 && place <= 10000)) throw new ApiError(422, '順位は1以上の整数で入力してください。');
      const end = deadline(until(), date());
      const rules = picked().map(use => {
        const old = props.rules.data()?.rules.find(rule => rule.ledger_id === row!.id && rule.use === use);
        return { ledger_id: row!.id, use, direction: direction(), reason: reason().trim(), ...end, ...(old && { replace_rule_id: old.id }),
          ...(direction() === 'prefer' && { rank: place, ...(effort() && { effort: effort() }) }) };
      });
      const result = await api<Schema['ModelPriorityListResponse']>(path, json('POST', { rules }));
      if (!rules.every(rule => result.rules.some(saved => saved.ledger_id === rule.ledger_id && saved.use === rule.use && saved.direction === rule.direction))) {
        throw new ApiError(502, '保存結果を確認できませんでした。');
      }
    }
    function saved() {
      kept.clear();
      void props.rules.reload();
      props.changed();
      props.close();
    }
    void work.run(kept.send(send), saved);
  }
  return <form class={[css.item, css.pb]} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <Show when={!props.model}>
      <Labeled name="モデル"><Select label="モデル" value={chosenModel()} change={id => { setModel(id); setRoute(''); setEffort(''); }}
        options={models().map(entry => [entry.id, choiceLabel(labelOf(entry), pickable().find(row => row.model_id === entry.id && !row.disabled_by) ? null : entry.rows[0]?.disabled_by)])} /></Labeled>
    </Show>
    <Show when={routes().length > 1 || chosenRoute()?.disabled_by}>
      <Labeled name="提供元"><Select label="提供元" value={chosenRoute()?.id ?? ''} change={id => { setRoute(id); setEffort(''); }}
        options={routes().map(row => [row.id, choiceLabel(routeName(row, routes()), row.disabled_by)])} /></Labeled>
    </Show>
    <Show when={props.model}>
      <div class={css.fl}><b>役割</b><div class={css.chips} role="group" aria-label="役割">
        <For each={targets}>{use => <Chip on={uses().includes(use) && free(use)} disabled={!free(use)}
          click={() => setUses(uses().includes(use) ? uses().filter(item => item !== use) : [...uses(), use])}>{roleTitle(use)}</Chip>}</For>
      </div></div>
    </Show>
    <div class={css.two}>
      <Labeled name="扱い"><Select label="扱い" value={direction()} change={setDirection} options={[['prefer', '優先'], ['avoid', '回避']]} /></Labeled>
      <Labeled name="期限"><Select label="期限" value={until()} change={setUntil} options={untils} /></Labeled>
      <Show when={until() === 'date'}><Labeled name="日時">
        <SingleDateField label="日時" withTime required value={date()} onChange={setDate} /></Labeled></Show>
      <Show when={direction() === 'prefer'}>
        <Labeled name="優先の順番">
          <input class={css.tin} type="number" min="1" max="10000" required value={rank()} onInput={e => setRank(e.currentTarget.value)} /></Labeled>
        <Show when={chosenRoute()?.priority_effort_options?.length}>
          <Labeled name="推論強度"><Select label="推論強度" value={effort()} change={setEffort}
            options={[['', '既定'], ...(chosenRoute()?.priority_effort_options ?? []).map(value => [value, value] as const)]} /></Labeled>
        </Show>
      </Show>
    </div>
    <Labeled name="理由（任意）"><input class={css.tin} maxlength={500} autocomplete="off" value={reason()} onInput={e => setReason(e.currentTarget.value)} /></Labeled>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.close(); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !chosenRoute() || !!chosenRoute()?.disabled_by}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>
  </form>;
}
