import { createDragReorder } from '../../operations/DragReorder';
import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { api, json } from '../../../platform';
import { modelLabel as choiceLabel } from '../../modelAvailability';
import { kanban, limitsPath, type Change, type Limits } from '../../work/api';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { Field, NumberField, Section, Segment, Select, Toggle } from '../../operations/parts';
import { AgentLimits, createAgent, hasAgent } from './settingsAgent';
import { ModelPane } from './settingsModel';
import { adminOnly, Note, SettingsPane, StoreState, when, type ItemProps } from '../../operations/settingsShared';
import {
  availability, byDifficulty, concurrency, difficulties, editRole, entries, isRole, kept, keepModel, labelOf, modelLabel, moveTo, observed, ranking,
  roleKeys, roleNames, saveCatalog, savePolicy, shownScore, type Difficulty, type Models, type RoleKey,
} from './settingsModels';
import { RolePrompt } from './settingsPrompt';
import { TemporaryRules, type Rules } from './settingsRules';
import { admin, createSaved, editPlane, type Plane, type Saved } from '../../operations/settingsStore';

interface Nsfw {
  can_update: boolean; local_model_id: string | null; local_models: Plane['models'];
}
const nsfwPath = '/api/aoidots/nsfw-models';
export const createNsfw = (on: () => boolean) => createSaved<Nsfw>(() => on() ? nsfwPath : undefined);
export interface SelectionProps extends ItemProps { models: Models; plane: Saved<Plane>; nsfw: Saved<Nsfw>; rules: Rules }

function localOptions(models: Plane['models'], current: string | null) {
  return models.filter(row => !row.disabled_by || row.id === current)
    .map(row => [row.id, choiceLabel(row.label, row.disabled_by)] as const);
}

function planeState(plane: Plane) {
  const { state, active, queued, error } = plane.runtime;
  if (plane.mode === 'cloud') {
    return 'クラウドで実行中です。' + (error ?? (state === 'ready' || state === 'busy' ? 'ローカルモデルも起動しています。' : state === 'starting' ? 'ローカルモデルは起動の途中です。' : 'ローカルモデルは起動していません。'));
  }
  if (error) return error;
  const name = plane.models.find(model => model.id === plane.model_id)?.label ?? plane.model_id;
  const head = state === 'unavailable' ? 'ローカルモデルを利用できません。' : state === 'starting' ? 'ローカルモデルを起動しています。' :
    state === 'idle' ? 'ローカルに設定中です。' : 'ローカルで実行中です。';
  return head + (name ? 'モデルは' + name + '、' : '') + '推論中' + active + '件、待機' + queued + '件';
}

function ControlForm(props: SelectionProps) {
  const plane = () => props.plane.data();
  const locked = () => !plane()?.can_update || !props.screen.online;
  const localName = () => {
    const data = props.nsfw.data();
    const row = data?.local_models.find(model => model.id === data.local_model_id);
    return row ? choiceLabel(row.label, row.disabled_by) : data ? data.local_model_id ?? '登録なし' : '';
  };
  return <Show when={plane()}>{data => <div class={css.form}>
    <Field name="会話モデルの実行先">
      <Segment label="会話モデルの実行先" value={data().mode} options={[['cloud', 'クラウド'], ['local', 'ローカル']]} disabled={locked()}
        change={mode => { if (mode !== data().mode) editPlane(props.plane, mode === 'local' ? { mode, roles: ['desk'] } : { mode }); }} />
    </Field>
    <Field name="現在の状態"><span>{planeState(data())}</span></Field>
    <Show when={data().mode === 'local'}>
      <Field name="ローカルモデル">
        <Select label="ローカルモデル" value={data().configured_model_id ?? ''} disabled={locked()} change={id => editPlane(props.plane, { model_id: id || null })}
          options={[['', '自動選択'], ...localOptions(data().models, data().configured_model_id)]} />
      </Field>
      <Field name="ローカルモデルの常駐">
        <Toggle on={data().keep_warm} label="ローカルモデルの常駐" disabled={locked()} change={keep_warm => editPlane(props.plane, { keep_warm })} />
      </Field>
      <Field name="クラウドへの自動切り替え">
        <Toggle on={data().cloud_fallback} label="クラウドへの自動切り替え" disabled={locked()} change={cloud_fallback => editPlane(props.plane, { cloud_fallback })} />
      </Field>
    </Show>
    <Show when={typeof data().adult_routing_enabled === 'boolean'}>
      <Field name="NSFWモデルを使う">
        <Toggle on={data().adult_routing_enabled === true} label="NSFWモデルを使う" disabled={locked()}
          change={on => { const { reload } = props.models; editPlane(props.plane, { adult_routing_enabled: on }, () => { void reload(); }); }} />
      </Field>
      <Field name="NSFW用ローカルモデル">
        <span>{localName()}</span>
        <button type="button" class={css.btn} onClick={() => props.go('selection', 'nsfw')}>編集</button>
      </Field>
    </Show>
  </div>}</Show>;
}

function RoleRow(props: SelectionProps & { role: RoleKey }) {
  const team = () => props.models.data();
  const first = createMemo(() => { const data = team(); return data && ranking(data, props.role).use[0]; });
  return <button type="button" class={[css.li, css.role]} aria-current={props.id === props.role ? 'true' : undefined} onClick={() => props.go('selection', props.role)}>
    <b>{roleNames[props.role]}</b>
    <Show when={team()} fallback={<><span /><span /></>}>{data => <>
      <span>{first() ? '1位 ' + modelLabel(data(), first()!.id) : '使えるモデルなし'}</span>
      <span>{byDifficulty(props.role) ? '難易度別' : 'スコア' + (data().model_selection.roles[props.role]?.minimum ?? 0) + '以上'}</span></>}</Show>
  </button>;
}

function Concurrency(props: Pick<SelectionProps, 'screen'>) {
  const store = createSaved<Limits>(() => limitsPath);
  const locked = () => !props.screen.online || !store.data()?.can_update || store.busy() || store.loading();
  createEffect(() => props.screen.online, (online, before) => {
    if (online && before === false && !untrack(store.busy)) void store.reload();
  });
  function save(change: Change) {
    if (locked()) return;
    store.change(now => ({ ...now, ...change }), (_, next) => kanban(change.paused === undefined ?
      { max_concurrent: next.max_concurrent } : { paused: next.paused }), undefined, change.paused === undefined ?
      { label: '同時に動ける担当の人数', display: change.max_concurrent + '人' } : { label: '担当の一時停止', display: change.paused ? 'オン' : 'オフ' });
  }
  return <div>
    <StoreState store={store} />
    <Show when={store.data()}>{data => <div class={css.form}>
      <Field name="同時に動ける担当の人数">
        <Select label="同時に動ける担当の人数" value={String(data().max_concurrent)} disabled={locked()}
          options={Array.from({length: data().max_concurrent_limit}, (_, i) => [String(i + 1), (i + 1) + '人'] as const)}
          change={value => { const max_concurrent = Number(value); if (max_concurrent !== data().max_concurrent) save({ max_concurrent }); }} />
      </Field>
      <Field name="担当を一時停止">
        <Toggle label="担当を一時停止" on={data().paused} disabled={locked()} change={paused => save({ paused })} />
      </Field>
    </div>}</Show>
    <Show when={store.busy()}><p role="status" class={css.dimt}>保存中…</p></Show>
  </div>;
}

export function SelectionMain(props: SelectionProps) {
  const team = () => props.models.data();
  const locked = () => !props.screen.online;
  const rows = createMemo(() => { const data = team(); return data ? entries(data) : []; });
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="担当の選び方" />
    <MainScroll>
      <StoreState store={props.plane} />
      <Show when={props.plane.data() && !props.plane.data()!.can_update}><Note>{adminOnly}</Note></Show>
      <Concurrency screen={props.screen} />
      <ControlForm {...props} />
      <Show when={admin(props.screen)}>
        <StoreState store={props.models} />
        <Show when={team()}>
          <Section title="役割">
            <div class={css.tb}>
              <For each={roleKeys}>{role => <RoleRow {...props} role={role} />}</For>
            </div>
          </Section>
        </Show>
        <Show when={team()}>{data =>
          <Section title="モデル">
            <div class={css.tb}>
              <div class={[css.li, css.mt, css.thead]} aria-hidden="true"><span>モデル</span><span>スコア</span><span>温存</span><span>同時実行数</span><span>状態</span></div>
              <For each={rows()} keyed={entry => entry.id}>{entry => {
                const state = createMemo(() => availability(data(), entry(), when));
                return <div class={[css.li, css.mt]} aria-current={props.id === 'model:' + entry().id ? 'true' : undefined}>
                  <button type="button" class={css.nm} onClick={() => props.go('selection', 'model:' + entry().id)}>{labelOf(entry())} ›</button>
                  <NumberField small label={labelOf(entry()) + 'のスコア'} max={100} placeholder="—" value={shownScore(entry())} disabled={locked() || !!observed(entry())}
                    change={score => saveCatalog(props.models, entry().id, { score })} />
                  <Toggle on={kept(data().model_selection, entry().id)} label={labelOf(entry()) + 'の温存'} disabled={locked()}
                    change={on => { const { id } = entry(); savePolicy(props.models, policy => keepModel(policy, id, on)); }} />
                  <span>{concurrency(entry())}</span><span class={state().ok ? css.ok : undefined}>{state().text}</span>
                </div>;
              }}</For>
            </div>
          </Section>}</Show>
      </Show>
      <Show when={!admin(props.screen)}><Note>管理者専用</Note></Show>
    </MainScroll>
  </>;
}

function RolePane(props: SelectionProps & { role: RoleKey; close: boolean }) {
  const [level, setLevel] = createSignal<Difficulty>('standard');
  const [all, setAll] = createSignal(false);
  const agent = createAgent(() => props.screen, () => hasAgent(props.role) ? props.role : undefined);
  const wanted = () => byDifficulty(props.role) ? level() : 'standard';
  /** 担当のモデルに要るスコア。難易度ごとに決まっていて、どの役割でも同じ。 */
  const needed = () => byDifficulty(props.role) ? props.models.data()?.auto_routes?.[props.role]?.[level()]?.[0]?.quality_target : undefined;
  const locked = () => !props.screen.online;
  return <SettingsPane item="selection" title={roleNames[props.role]} go={props.go} close={props.close}>
    <StoreState store={props.models} />
    <Show when={props.models.data()}>{team => {
      const policy = () => team().model_selection;
      const ranks = createMemo(() => ranking(team(), props.role, wanted()));
      const score = (id: string) => team().model_catalog[id]?.score ?? '—';
      const reorder = createDragReorder({
        count: () => ranks().use.length,
        disabled: () => locked() || props.models.busy(),
        canMove: (from, to) => ranks().use.slice(Math.min(from,to), Math.max(from,to)+1).every(row => row.movable),
        move(from, to) {
          const role = props.role, level = wanted();
          const fromId = ranks().use[from]?.id, toId = ranks().use[to]?.id;
          if (fromId && toId && fromId !== toId) savePolicy(props.models, (now, data) => moveTo(now, data, role, level, fromId, toId));
        },
      });
      return <>
        <Section title="選出順位">
          <Show when={needed() != null}><span>最低スコア {needed()}</span></Show>
          <Show when={byDifficulty(props.role)}><div style={{ 'margin-bottom': '10px' }}>
            <Segment label="作業の難易度" value={level()} options={difficulties} change={setLevel} /></div></Show>
          <div class={css.tb}>
            <div class={[css.li, css.rk, css.thead]} aria-hidden="true"><span /><span>モデル</span><span>スコア</span></div>
            <For each={ranks().use} keyed={row => row.id} fallback={<p class={css.none}>使えるモデルなし</p>}>{(row, i) => <div class={[css.li, css.rk]} {...reorder.row(i)}>
              <span>{i() + 1}</span>
              <b>{modelLabel(team(), row().id)}<small>{row().why}{kept(policy(), row().id) ? ' · 温存' : ''}</small></b>
              <span>{row().row.score ?? score(row().id)}</span>
            </div>}</For>
          </div>
          <Show when={policy().role_order[props.role]?.length}>
            <button type="button" class={css.btn} style={{ 'margin-top': '10px' }} disabled={locked()}
              onClick={() => savePolicy(props.models, now => ({ ...now, role_order: { ...now.role_order, [props.role]: [] } }))}>スコア順に戻す</button>
          </Show>
        </Section>
        <Show when={ranks().out.length}>
          <Section title="対象外モデル"><div class={css.tb}><For each={all() || ranks().out.length <= 10 ? ranks().out : ranks().out.slice(0, 8)} keyed={row => row.id}>{row => <div class={[css.li, css.rk]} data-off="">
            <span /><b>{modelLabel(team(), row().id)}<small>{row().why}
              <Show when={row().why.startsWith('温存')}><button type="button" class={css.lnk} onClick={() => props.go('selection', 'model:' + row().id)}>開く ›</button></Show>
            </small></b><span>{score(row().id)}</span>
          </div>}</For></div>
            <Show when={ranks().out.length > 10}><button type="button" class={css.lnk} aria-expanded={all() ? 'true' : 'false'} onClick={() => setAll(value => !value)}>
              {all() ? '一部だけ表示' : '残り' + (ranks().out.length - 8) + '件を表示'}</button></Show></Section>
        </Show>
        <Show when={!byDifficulty(props.role)}><div class={css.form}><Field name="最低スコア">
          <NumberField small required label="最低スコア" max={100} value={policy().roles[props.role]?.minimum} disabled={locked()}
            change={minimum => { const role = props.role; if (minimum !== null) savePolicy(props.models, now => editRole(now, role, { minimum })); }} /></Field></div></Show>
        <TemporaryRules screen={props.screen} team={team()} rules={props.rules} role={props.role} changed={() => { void props.models.reload(); }} />
      </>;
    }}</Show>
    <Show when={hasAgent(props.role)}><AgentLimits screen={props.screen} agent={agent} /></Show>
    <Show when={props.role === 'desk' || hasAgent(props.role)}>
      <RolePrompt screen={props.screen} role={props.role} agent={agent} />
    </Show>
  </SettingsPane>;
}

function NsfwPane(props: SelectionProps) {
  const locked = () => !props.nsfw.data()?.can_update || !props.screen.online;
  return <SettingsPane item="selection" title="NSFW用ローカルモデル" go={props.go} close>
    <StoreState store={props.nsfw} />
    <Show when={props.nsfw.data()}>{data => <>
      <Show when={!data().can_update}><Note>{adminOnly}</Note></Show>
      <Section title="ローカル">
        <Select label="ローカルのNSFW用モデル" value={data().local_model_id ?? ''} disabled={locked()}
          options={[['', '登録なし'], ...localOptions(data().local_models, data().local_model_id)]}
          change={id => { const { reload } = props.models; props.nsfw.change(now => ({ ...now, local_model_id: id || null }),
            (base, next) => api<Nsfw>(nsfwPath, json('PATCH', { local: { model_id: next.local_model_id, expected: base.local_model_id } })), () => { void reload(); }, { label: 'ローカルのNSFW用モデル', display: id || '登録なし' }); }} />
      </Section>
    </>}</Show>
  </SettingsPane>;
}

export function SelectionPane(props: SelectionProps) {
  const model = () => props.id?.startsWith('model:') ? props.id.slice(6) : undefined;
  const role = () => props.id && isRole(props.id) ? props.id : 'desk';
  return <Show when={props.id !== 'nsfw'} fallback={<NsfwPane {...props} />}>
    <Show when={admin(props.screen)} fallback={<SettingsPane item="selection" title="役割とモデル" go={props.go}><Note>管理者専用</Note></SettingsPane>}>
      <Show when={model()} keyed fallback={<Show when={role()} keyed>{key => <RolePane {...props} role={key} close={!!props.id} />}</Show>}>
        {id => <ModelPane {...props} model={id} />}
      </Show>
    </Show>
  </Show>;
}
