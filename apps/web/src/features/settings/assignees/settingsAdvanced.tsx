import { createSignal, Show } from 'solid-js';

import { api, json } from '../../../platform';
import type { Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { Confirm, Field, NumberField, Section, Select, Toggle } from '../../operations/parts';
import { adminOnly, Note, StoreState, type ItemProps } from '../../operations/settingsShared';
import { createSaved } from '../../operations/settingsStore';

type Context = Schema['AoidotsContextSettingsOut'];
type Fastsh = Schema['FastshSettingsResponse'];
type Values = Context['settings'];
type Size = 'max_output_tokens' | 'context_window_tokens' | 'compaction_percent' | 'retain_history_tokens' | 'cache_min_prefix_tokens';
const paths = { context: '/api/aoidots/context-settings', fastsh: '/api/aoidots/fastsh-settings' };

export function AdvancedMain(props: ItemProps) {
  const context = createSaved<Context>(() => paths.context);
  const fastsh = createSaved<Fastsh>(() => paths.fastsh);
  const [asking, setAsking] = createSignal(false);
  const save = (next: Partial<Values>, label = 'コンテキストとキャッシュ') => context.change(
    now => ({ ...now, settings: { ...now.settings, ...next } }),
    (_, target) => api<Context>(paths.context, json('PATCH', Object.fromEntries(
      (Object.keys(next) as (keyof Values)[]).map(key => [key, target.settings[key]])))),
    undefined, { label, display: Object.keys(next).length === 1 ? String(Object.values(next)[0] ?? '自動') : '既定値' });
  const size = (key: Size, name: string, min = 1, max?: number) => <Field name={name}>
    <NumberField label={name} value={context.data()!.settings[key]} min={min} {...(max && { max })} placeholder="自動" disabled={!props.screen.online || !context.data()!.can_update} change={value => save({ [key]: value }, name)} /></Field>;
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="詳細設定" />
    <MainScroll>
      <Show when={context.data() && !context.data()!.can_update}><Note>{adminOnly}</Note></Show>
      <StoreState store={context} />
      <Show when={context.data()}>{data => <>
        <Section title="コンテキスト"><div class={css.form}>
          {size('max_output_tokens', '出力の上限（トークン）')}
          {size('context_window_tokens', '入力と出力の合計（トークン）', 1024, 1_050_000)}
          {size('compaction_percent', '履歴圧縮のしきい値（%）', 1, 100)}
          {size('retain_history_tokens', '履歴の保持量（トークン）')}
        </div></Section>
        <Section title="キャッシュ"><div class={css.form}>
          <Field name="キャッシュの再利用"><Select label="キャッシュの再利用" value={data().settings.cache_reuse} options={[['auto', '自動'], ['off', '無効']]}
            disabled={!props.screen.online || !data().can_update} change={value => save({ cache_reuse: value }, 'キャッシュの再利用')} /></Field>
          <Field name="キャッシュの保持期間"><Select label="キャッシュの保持期間" value={data().settings.cache_retention} options={[['auto', '自動'], ['short', '短期'], ['long', '長期']]}
            disabled={!props.screen.online || !data().can_update} change={value => save({ cache_retention: value }, 'キャッシュの保持期間')} /></Field>
          {size('cache_min_prefix_tokens', 'キャッシュの最小長（トークン）')}
        </div></Section></>}</Show>
      <div><StoreState store={fastsh} />
        <Show when={fastsh.data()}>{data => <Section title="コマンド"><div class={css.form}>
          <Field name="fastsh">
            <Show when={!data().available || data().env_override !== null}><span>{!data().available ? 'このPCでは利用不可' : '環境変数で指定中'}</span></Show>
            <Toggle on={data().enabled} label="fastsh" disabled={!props.screen.online || !data().can_edit || !data().available || data().env_override !== null}
              change={enabled => fastsh.change(now => ({ ...now, enabled, configured_enabled: enabled }), (_, next) => api<Fastsh>(paths.fastsh, json('PATCH', { enabled: next.enabled })), undefined, { label: 'fastsh', display: enabled ? 'オン' : 'オフ' })} /></Field>
        </div></Section>}</Show></div>
      <Show when={context.data()?.can_update}>
        <Show when={asking()} fallback={<div class={css.opts}><button type="button" class={css.btn} disabled={!props.screen.online} onClick={() => setAsking(true)}>既定値に戻す</button></div>}>
          <Confirm text="コンテキストとキャッシュを既定値に戻しますか？" yes="既定値に戻す" cancel={() => setAsking(false)} run={() => {
            setAsking(false);
            save(context.data()!.defaults);
          }} /></Show>
      </Show>
    </MainScroll>
  </>;
}
