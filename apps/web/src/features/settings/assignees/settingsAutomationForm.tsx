import { createDragReorder } from '../../operations/DragReorder';
import { createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { api, ApiError, json, type ScreenProps } from '../../../platform';
import { ComboBox } from '../../../shell/ComboBox';
import { action, createQuery, operationKey } from '../../operations/async';
import { automationPath, myAgents, type Automation, type Destination, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Chip, Confirm, Labeled, Section, Segment, Select } from '../../operations/parts';
import { draftOf, events, filters, filterTitles, methods, modes, newStep, payload, weekdays, type Draft, type StepDraft } from './schedule';
import { ActionState, ReadState } from '../../operations/shared';
import { admin } from '../../operations/settingsStore';
import { createKept } from './kept';

type Editor = { draft: Draft; set: (changes: Partial<Draft>) => void };
const pairs = <T extends string>(map: Record<T, string>) => Object.entries(map) as [T, string][];

function Trigger(props: Editor) {
  const f = () => props.draft;
  const text = (name: string, value: string, set: (value: string) => void, type = 'text', extra: { min?: string; max?: string; placeholder?: string; required?: boolean; maxlength?: number } = {}) =>
    <input class={css.tin} aria-label={name} type={type} value={value} autocomplete="off" {...extra} onInput={e => set(e.currentTarget.value)} />;
  return <Section title="開始条件"><div class={css.fieldset}>
    <Segment label="開始条件の種類" value={f().kind} options={[['schedule', '日時を指定'], ['event', 'イベント']]} change={kind => props.set({ kind })} />
    <Show when={f().kind === 'schedule'} fallback={<>
      <Labeled name="イベント"><Select label="イベント" value={f().event} options={pairs(events)} change={event => props.set({ event, filters: {} })} /></Labeled>
      <div class={css.two}><For each={filters[f().event]}>{key =>
        <Labeled name={filterTitles[key]!}>{text(filterTitles[key]!, f().filters[key] ?? '', value => props.set({ filters: { ...f().filters, [key]: value } }), 'text', { placeholder: 'すべて', maxlength: 200 })}</Labeled>}</For></div>
      <Labeled name="追加条件">
        <textarea class={css.tin} rows={2} maxlength={4000} value={f().semantic} onInput={e => props.set({ semantic: e.currentTarget.value })} /></Labeled>
    </>}>
      <div class={css.two}>
        <Labeled name="頻度"><Select label="頻度" value={f().mode} options={pairs(modes)} change={mode => props.set({ mode })} /></Labeled>
        <Labeled name="タイムゾーン">{text('タイムゾーン', f().timezone, timezone => props.set({ timezone }), 'text', { required: true })}</Labeled>
      </div>
      <Show when={f().mode === 'once'}><Labeled name="実行日時">{text('実行日時', f().at, at => props.set({ at }), 'datetime-local', { required: true })}</Labeled></Show>
      <Show when={f().mode === 'interval'}><Labeled name="間隔（分）">{text('間隔（分）', f().interval, interval => props.set({ interval }), 'number', { min: '1', max: '525600', required: true })}</Labeled></Show>
      <Show when={f().mode === 'cron'}><Labeled name="Cron">{text('Cron', f().cron, cron => props.set({ cron }), 'text', { required: true })}</Labeled></Show>
      <Show when={f().mode === 'monthly'}><Labeled name="実行日"><Select label="実行日" value={f().monthDay} change={monthDay => props.set({ monthDay })}
        options={[...Array.from({ length: 31 }, (_, i) => [String(i + 1), i + 1 + '日'] as const), ['-1', '末日']]} /></Labeled></Show>
      <Show when={f().mode === 'weekly'}><div class={css.fl}><b>曜日</b><div class={css.chips} role="group" aria-label="曜日"><For each={weekdays}>{(day, i) =>
        <Chip on={f().days.includes(i())} click={() => props.set({ days: f().days.includes(i()) ? f().days.filter(other => other !== i()) : [...f().days, i()] })}>{day}</Chip>}</For></div></div></Show>
      <Show when={['daily', 'weekly', 'monthly'].includes(f().mode)}><Labeled name="開始時刻">{text('開始時刻', f().time, time => props.set({ time }), 'time', { required: true })}</Labeled></Show>
      <div class={css.two}>
        <Labeled name="実行時間帯（開始）">{text('実行時間帯（開始）', f().start, start => props.set({ start }), 'time')}</Labeled>
        <Labeled name="実行時間帯（終了）">{text('実行時間帯（終了）', f().end, end => props.set({ end }), 'time')}</Labeled>
      </div>
    </Show>
  </div></Section>;
}

function Steps(props: Editor & { admin: boolean }) {
  const [swap, setSwap] = createSignal<{ index: number; method: StepDraft['method'] }>();
  const edit = (index: number, change: Partial<StepDraft>) => props.set({ steps: props.draft.steps.map((step, i) => i === index ? { ...step, ...change } : step) });
  function moveStep(index: number, to: number) {
    const steps = [...props.draft.steps];
    const [item] = steps.splice(index, 1);
    if (item) { steps.splice(to, 0, item); props.set({ steps }); }
  }
  const reorder = createDragReorder({ count: () => props.draft.steps.length, move: moveStep });
  return <div class={css.fieldset}>
    <For each={props.draft.steps} keyed={false} fallback={<p class={css.dimt}>手順なし</p>}>{(step, i) => <div class={css.item} {...reorder.row(() => i)}>
      <div class={css.opts}><b>手順{i + 1}</b>
        <Select label={'手順' + (i + 1) + 'の種類'} value={step().method} options={pairs(methods).filter(([id]) => id !== 'registered_script' || props.admin || step().method === id)}
          change={method => { if (step().instruction || step().parameters !== newStep(step().method).parameters) setSwap({ index: i, method }); else edit(i, newStep(method)); }} />
        <button type="button" class={css.btn} onClick={() => props.set({ steps: props.draft.steps.filter((_, other) => other !== i) })}>削除</button>
      </div>
      <Show when={swap()?.index === i}><Confirm text="種類を変えると、この手順の入力は消えます。" yes="変更する" cancel={() => setSwap(undefined)}
        run={() => { edit(i, newStep(swap()!.method)); setSwap(undefined); }} /></Show>
      <Show when={step().method === 'ai'} fallback={<>
        <textarea class={css.tin} rows={5} required spellcheck="false" aria-label={'手順' + (i + 1) + 'の内容'} placeholder="設定（JSON）" value={step().parameters} onInput={e => edit(i, { parameters: e.currentTarget.value })} />
      </>}>
        <textarea class={css.tin} rows={2} required maxlength={20000} aria-label={'手順' + (i + 1) + 'の内容'} placeholder="AIへの指示" value={step().instruction} onInput={e => edit(i, { instruction: e.currentTarget.value })} />
      </Show>
    </div>}</For>
    <Show when={props.draft.steps.length < 12}><p><button type="button" class={css.btn} onClick={() => props.set({ steps: [...props.draft.steps, newStep()] })}>手順を追加</button></p></Show>
  </div>;
}

export function AutomationForm(props: { screen: ScreenProps; original?: Automation | undefined; cancel: () => void; saved: (row: Automation) => void }) {
  const start = untrack(() => draftOf(props.original));
  const base = JSON.stringify(start);
  const kept = createKept<Draft>(() => props.screen, () => 'automation:' + (props.original?.id ?? 'new'), () => start);
  const draft = kept.value, setDraft = kept.set;
  const [leave, setLeave] = createSignal<Draft['execution_mode']>();
  const work = action(), key = operationKey();
  const dirty = createMemo(() => JSON.stringify(draft()) !== base);
  const projects = createQuery<{ projects: Destination[] }>(() => '/api/projects');
  const agents = createQuery<Schema['AgentIdentityListResponse']>(() => '/api/agents?state=active&limit=200');
  const owned = createMemo(() => myAgents(agents.data()?.agents ?? [], props.screen.user?.id));
  const edit = (change: Partial<Draft>) => { work.clear(); setDraft(old => ({ ...old, ...change })); };
  function method(next: Draft['execution_mode']) {
    if (next === draft().execution_mode) return;
    if (next === 'card' && draft().steps.length) setLeave(next);
    else edit({ execution_mode: next });
  }
  function save() {
    if (!props.screen.online || !dirty()) return;
    const value = draft(), prior = props.original, isAdmin = admin(props.screen);
    async function send() {
      const body = payload(value, isAdmin);
      if (!prior) return api<Automation>('/api/automations?request_id=' + key.claim(body), json('POST', body));
      const latest = await api<Automation>(automationPath(prior.id));
      if (JSON.stringify(draftOf(latest)) !== base) throw new ApiError(409, '別の画面でこの自動化が変わりました。入力を控えてから、開き直してください。');
      return api<Automation>(automationPath(prior.id), json('PUT', body));
    }
    function saved(row: Automation) {
      if (!row?.id || prior && row.id !== prior.id) { work.setError('保存結果を確認できませんでした。一覧を再取得してください。'); return; }
      key.clear();
      kept.clear();
      props.saved(row);
    }
    void work.run(kept.send(send), saved);
  }
  return <form class={css.fieldset} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <fieldset class={css.fieldset} disabled={work.busy()}>
      <Labeled name="名前"><input class={css.tin} required maxlength={255} autocomplete="off" value={draft().name} onInput={e => edit({ name: e.currentTarget.value })} /></Labeled>
      <Labeled name="作業内容"><textarea class={css.tin} rows={4} required maxlength={20000} value={draft().goal} onInput={e => edit({ goal: e.currentTarget.value })} /></Labeled>
      <Trigger draft={draft()} set={edit} />
      <Section title="実行方法"><div class={css.fieldset}>
        <Segment label="実行方法" value={draft().execution_mode} options={[['direct', '直接実行'], ['card', 'チャットで進める']]} change={method} />
        <Show when={leave()}>{next => <Confirm text="チャットでの実行に変えると、手順は消えます。" yes="変更する" cancel={() => setLeave(undefined)}
          run={() => { edit({ execution_mode: next(), steps: [] }); setLeave(undefined); }} />}</Show>
        <div class={css.two}>
          <div class={css.fl}><b>プロジェクト</b><ComboBox label="プロジェクト" value={draft().project_id ?? ''} change={id => edit({ project_id: id || null })} placeholder="登録済みのプロジェクト"
            options={[{ value: '', label: '個人' }, ...(projects.data()?.projects ?? []).map(row => ({ value: row.id, label: row.name }))]} /></div>
          <Labeled name="実行者"><Select label="実行者" value={draft().agent_id ?? ''} change={id => edit({ agent_id: id || null })}
            options={[['', '既定'],
              ...(draft().agent_id && !owned().some(row => row.id === draft().agent_id) ? [[draft().agent_id!, '登録済みの実行者'] as const] : []),
              ...owned().map(row => [row.id, row.display_name] as const)]} /></Labeled>
        </div>
        <ReadState busy={false} error={projects.error()} retry={() => void projects.reload()} />
        <ReadState busy={false} error={agents.error()} retry={() => void agents.reload()} />
        <Show when={draft().execution_mode === 'direct'}><Steps draft={draft()} set={edit} admin={admin(props.screen)} /></Show>
      </div></Section>
      <div class={css.two}>
        <Labeled name="遅延時の扱い"><Select label="遅延時の扱い" value={draft().missed_policy ?? 'skip'} options={[['skip', '見送る'], ['run_latest', '直近の1回を実行']]} change={missed_policy => edit({ missed_policy })} /></Labeled>
        <Labeled name="重複時の扱い"><Select label="重複時の扱い" value={draft().overlap_policy ?? 'skip'} options={[['skip', '見送る'], ['wait', '完了を待つ']]} change={overlap_policy => edit({ overlap_policy })} /></Labeled>
        <Show when={draft().execution_mode === 'direct'}>
          <Labeled name="通知"><Select label="通知" value={draft().notify ?? 'failure'} options={[['none', 'なし'], ['failure', '失敗時'], ['all', '毎回']]} change={notify => edit({ notify })} /></Labeled>
        </Show>
      </div>
    </fieldset>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.cancel(); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !dirty()}>{work.busy() ? '保存中…' : props.original ? '保存' : '作成'}</button>
    </div>
  </form>;
}
