import { createMemo, For, Show } from 'solid-js';

import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { Field, NumberField, Section, Toggle } from '../../operations/parts';
import { MuseSignIn } from './settingsMuseSignIn';
import { GptDots } from './settingsGptDots';
import { Note, SettingsPane, StoreState, type ItemProps } from '../../operations/settingsShared';
import {
  enableModel, entries, hasDetail, kept, keepModel, keepProvider, labelOf, providerGroups, providerName, providerStatus, purposeGroup, purposeRule, routeText,
  savePolicy, scopeGroup, setPurpose, type Models, type Team,
} from './settingsModels';
import { admin, editPlane, type Plane, type Saved } from '../../operations/settingsStore';

export interface ProviderProps extends ItemProps { models: Models; plane: Saved<Plane> }
export const pausedOf = (plane: Saved<Plane>) => plane.data()?.paused_harnesses ?? [];
/** 有効と無効の数。左の一覧に出す。 */
export function providerCount(team: Team, paused: readonly string[]) {
  const ids = providerGroups(team).flatMap(group => group.ids);
  const on = ids.filter(id => !paused.includes(id)).length;
  return { on, off: ids.length - on };
}

function switchProvider(props: ProviderProps, id: string, on: boolean) {
  editPlane(props.plane, now => ({ paused_harnesses: on ? now.paused_harnesses.filter(item => item !== id) : [...new Set([...now.paused_harnesses, id])] }),
    () => { void props.models.reload(); });
}
const locked = ({ screen, plane }: ProviderProps) => !screen.online || !plane.data()?.can_update;
/** 温存のスイッチ。一覧と右側で同じ値を切り替える。対象にならない提供元では出さない。 */
const keepable = (team: Team, id: string) => !!scopeGroup(team, id);
function ProviderKeep(props: ProviderProps & { provider: string; label: string }) {
  return <Toggle on={props.models.data()!.model_selection.job_harness_scope?.[props.provider] === 'lead_only'} label={props.label} disabled={locked(props)}
    change={on => { const id = props.provider; savePolicy(props.models, now => keepProvider(now, id, on)); }} />;
}
function ModelKeep(props: ProviderProps & { model: string; label: string }) {
  return <Toggle on={kept(props.models.data()!.model_selection, props.model)} label={props.label} disabled={locked(props)}
    change={on => { const id = props.model; savePolicy(props.models, now => keepModel(now, id, on)); }} />;
}
const Unavailable = () => <Note>管理者専用</Note>;

export function ProvidersMain(props: ProviderProps & { shown: string | undefined }) {
  const groups = createMemo(() => { const team = props.models.data(); return team ? providerGroups(team) : []; });
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="プロバイダー" />
    <MainScroll>
      <Show when={admin(props.screen)} fallback={<Unavailable />}>
        <StoreState store={props.plane} /><StoreState store={props.models} />
        <Show when={props.plane.data() && props.models.data()}>
          <For each={groups()} keyed={group => group.name}>{group => <Section title={group().name}><div class={css.tb}>
            <div class={[css.li, css.um, css.thead]} aria-hidden="true"><span>経路</span><span>状態</span><span>有効</span><span>温存</span></div>
            <For each={group().ids} keyed={id => id}>{id => <div class={[css.li, css.um]} aria-current={props.shown === id() ? 'true' : undefined}>
              <Show when={hasDetail(props.models.data()!, id())} fallback={<b>{providerName(id())}</b>}>
                <button type="button" class={css.nm} onClick={() => props.go('providers', id())}>{providerName(id())} ›</button></Show>
              <span>{providerStatus(props.models.data()!, id())}</span>
              <Toggle on={!pausedOf(props.plane).includes(id())} label={providerName(id()) + 'を有効にする'} disabled={locked(props)}
                change={on => switchProvider(props, id(), on)} />
              <Show when={keepable(props.models.data()!, id())}><ProviderKeep {...props} provider={id()} label={providerName(id()) + 'を温存する'} /></Show>
            </div>}</For>
          </div></Section>}</For>
        </Show>
      </Show>
    </MainScroll>
  </>;
}
export function defaultProvider(team: Team | undefined) {
  return team && ['claude_code', ...team.model_ledger.map(row => row.executor)].find(id => hasDetail(team, id));
}

export function ProviderPane(props: ProviderProps & { provider: string }) {
  return <SettingsPane item="providers" title={providerName(props.provider)} go={props.go}>
    <StoreState store={props.plane} /><StoreState store={props.models} />
    <Show when={props.models.data()}>{team => {
      const policy = () => team().model_selection;
      const purpose = () => purposeGroup(team(), props.provider);
      return <div class={css.form}>
        <Field name="状態"><span>{providerStatus(team(), props.provider)}</span></Field>
        <Show when={keepable(team(), props.provider)}>
          <Field name="温存"><ProviderKeep {...props} label="温存" /></Field></Show>
        <Show when={props.provider === 'gpt_dots'}><GptDots {...props} /></Show>
        <Show when={props.provider === 'muse'}><MuseSignIn {...props} /></Show>
        <Show when={purpose()}>{group => <>
          <Field name="NeonとHeliumの使い分け">
            <Toggle on={purposeRule(policy(), group()).mode === 'split'} label="NeonとHeliumの使い分け" disabled={locked(props)}
              change={on => savePolicy(props.models, now => setPurpose(now, group(), { mode: on ? 'split' : 'legacy' }))} /></Field>
          <Show when={purposeRule(policy(), group()).mode === 'split'}>
            <Field name="直近の実測速度"><span>{speeds(group().desk_measured_tps)}</span></Field>
            <Field name="会話の最低速度（tok/s）">
              <NumberField small label="会話の最低速度" min={1} max={250} value={purposeRule(policy(), group()).desk_min_tps} disabled={locked(props)}
                change={desk_min_tps => savePolicy(props.models, now => setPurpose(now, group(), { desk_min_tps }))} /></Field></Show>
        </>}</Show>
      </div>;
    }}</Show>
  </SettingsPane>;
}
function speeds(measured: Record<string, number | null>) {
  const known = Object.values(measured).filter((value): value is number => value !== null);
  return known.length ? known.map(value => value.toFixed(1)).join('、') + ' tok/s' : '未計測';
}

/* ---- 利用モデル ---- */
export const disabledModels = (team: Team) => team.disabled_models.length;

export function ModelsMain(props: ProviderProps & { shown: string | undefined }) {
  const rows = createMemo(() => { const team = props.models.data(); return team ? entries(team) : []; });
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="利用モデル" />
    <MainScroll>
      <Show when={admin(props.screen)} fallback={<Unavailable />}>
        <StoreState store={props.plane} /><StoreState store={props.models} />
        <Show when={props.models.data()}><div class={css.tb}>
          <div class={[css.li, css.um, css.thead]} aria-hidden="true"><span>モデル</span><span>経路・状態</span><span>有効</span><span>温存</span></div>
          <For each={rows()} keyed={entry => entry.id}>{entry =>
            <div class={[css.li, css.um]} aria-current={props.shown === entry().id ? 'true' : undefined}>
              <button type="button" class={css.nm} onClick={() => props.go('models', entry().id)}>{labelOf(entry())} ›</button>
              <div><For each={entry().rows} keyed={row => row.id}>{row =>
                <div>{routeText(props.models.data()!, pausedOf(props.plane), row(), entry().rows)}</div>}</For></div>
              <Toggle on={!props.models.data()!.disabled_models.includes(entry().id)} label={labelOf(entry()) + 'を有効にする'} disabled={locked(props)}
                change={on => enableModel(props.models, entry().id, on, props.plane.reload)} />
              <ModelKeep {...props} model={entry().id} label={labelOf(entry()) + 'を温存する'} />
            </div>}</For>
        </div></Show>
      </Show>
    </MainScroll>
  </>;
}

export function UsedModelPane(props: ProviderProps & { model: string }) {
  const entry = createMemo(() => { const team = props.models.data(); return team && entries(team).find(row => row.id === props.model); });
  return <SettingsPane item="models" title={entry() ? labelOf(entry()!) : props.model} go={props.go}>
    <StoreState store={props.models} />
    <Show when={entry()} fallback={<Show when={props.models.data()}><p class={css.none}>このモデルは見つかりません。</p></Show>}>{row => <>
      <Section title="経路・状態"><div class={css.tb}><For each={row().rows} keyed={route => route.id}>{route =>
        <div class={css.li}>{routeText(props.models.data()!, pausedOf(props.plane), route(), row().rows)}</div>}</For></div></Section>
      <div class={css.form}><Field name="温存"><ModelKeep {...props} model={row().id} label="温存" /></Field></div>
      <p><button type="button" class={css.lnk} onClick={() => props.go('selection', 'model:' + row().id)}>選出順位 ›</button></p>
    </>}</Show>
  </SettingsPane>;
}
