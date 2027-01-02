import { createMemo, createSignal, For, Show, untrack } from 'solid-js';

import { SingleDateField } from '../../../DateField';
import type { CatalogModel, Model } from '../selection';
import { action, createQuery } from '../../operations/async';
import { sourceUrl } from '../../apps/opportunities/business';
import { date, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Facts, Field, Labeled, NumberField, Section, Select, Toggle } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';
import type { SelectionProps } from './settingsSelection';
import { SettingsPane, StoreState, when } from '../../operations/settingsShared';
import {
  availability, concurrency, effortsOf, entries, kept, keepModel, labelOf, observed, ranking, roleKeys, roleNames, routeDetail, routeName, routeText, saveCatalog,
  savePolicy, setEffort, shownScore, type Entry, type RoleKey,
} from './settingsModels';
import { TemporaryRules } from './settingsRules';
import { saveSetting } from '../../operations/settingsStore';
import { createKept } from './kept';

const usd = (value: number | null) => value === null ? '不明' : '$' + value.toLocaleString('ja-JP', { maximumFractionDigits: 9 });
const windowName = (minutes: number | null, key: string) => !minutes ? key : minutes % 10080 === 0 ? (minutes === 10080 ? '週間' : minutes / 10080 + '週間') :
  minutes % 1440 === 0 ? minutes / 1440 + '日間' : minutes % 60 === 0 ? minutes / 60 + '時間' : minutes + '分間';

export function ModelPane(props: SelectionProps & { model: string }) {
  const team = () => props.models.data();
  const entry = createMemo(() => { const data = team(); return data && entries(data).find(row => row.id === props.model); });
  const locked = () => !props.screen.online;
  const [pricing, setPricing] = createSignal(false);
  const [history, setHistory] = createSignal(false);
  return <SettingsPane item="selection" title={entry() ? labelOf(entry()!) : props.model} go={props.go} close>
    <StoreState store={props.models} />
    <Show when={team() && !entry()}><p class={css.none}>このモデルは見つかりません。</p></Show>
    <Show when={team()}>{data => <Show when={entry()}>{row => {
      const policy = () => data().model_selection;
      const ranks = createMemo(() => new Map(roleKeys.map(role => [role, ranking(data(), role)] as const)));
      const live = () => observed(row());
      const state = createMemo(() => availability(data(), row(), when));
      const notes = () => [row().model.score_source, row().model.score_note].filter(Boolean).join(' ');
      return <>
        <div class={css.form}>
          <Field name="スコア">
            <NumberField small label="スコア" max={100} placeholder="—" value={shownScore(row())} disabled={locked() || !!live()}
              change={score => saveCatalog(props.models, row().id, { score })} /></Field>
          <Show when={live()}><Field name="実際に動いているモデル">
            <span>{live()?.label}</span></Field></Show>
          <Field name="温存">
            <Toggle on={kept(policy(), row().id)} label="温存" disabled={locked()} change={on => savePolicy(props.models, now => keepModel(now, row().id, on))} /></Field>
        </div>
        <Section title="役割別の順位"><div class={css.tb}>
          <div class={[css.li, css.mr, css.thead]} aria-hidden="true"><span>役割</span><span>順位</span><span>推論強度</span></div>
          <For each={roleKeys}>{role => <RoleRank role={role} row={row()} />}</For>
        </div></Section>
        <TemporaryRules screen={props.screen} team={data()} rules={props.rules} model={row().id} changed={() => { void props.models.reload(); }} />
        <Facts rows={[
          ['経路', row().rows.map(route => routeText(data(), props.plane.data()?.paused_harnesses ?? [], route, row().rows)).join('、')],
          ['同時実行数', concurrency(row())],
          ['状態', state().text],
          ['利用枠', <Quota {...props} row={row()} />],
          ['料金', <>{'入力 ' + usd(row().model.input_usd_per_1m) + '、出力 ' + usd(row().model.output_usd_per_1m) + '（100万トークン）'}
            {row().model.price_checked_at ? ' · ' + row().model.price_checked_at + '確認' : ''}
            <Show when={sourceUrl(row().model.pricing_url)}>{url => <> · <a href={url()} target="_blank" rel="noopener noreferrer">料金表 ↗</a></>}</Show><br />
            <button type="button" class={css.lnk} aria-expanded={pricing() ? 'true' : 'false'} onClick={() => setPricing(true)}>料金と確認日を編集</button></>],
          ['スコアの根拠', notes()],
          ['測定履歴', <button type="button" class={css.lnk} aria-expanded={history() ? 'true' : 'false'} onClick={() => setHistory(on => !on)}>{history() ? '閉じる' : '開く ›'}</button>],
        ]} />
        <Show when={pricing()}><PriceForm {...props} row={row()} close={() => setPricing(false)} /></Show>
        <Show when={history()}><Section title="測定履歴"><For each={row().rows} keyed={route => route.id}>{route => <Benchmarks route={route()} />}</For></Section></Show>
      </>;

      function RoleRank(item: { role: RoleKey; row: Entry }) {
        const place = createMemo(() => ranks().get(item.role)!.use.findIndex(rank => rank.id === item.row.id));
        const why = () => ranks().get(item.role)!.out.find(rank => rank.id === item.row.id)?.why ?? '対象外';
        const efforts = createMemo(() => effortsOf(policy(), item.role, item.row));
        return <div class={[css.li, css.mr]}>
          <button type="button" class={css.nm} onClick={() => props.go('selection', item.role)}>{roleNames[item.role]}</button>
          <span class={place() < 0 ? undefined : css.ok}>{place() < 0 ? '使わない（' + why() + '）' : place() + 1 + '位（' + ranks().get(item.role)!.use[place()]!.why + '）'}</span>
          <Show when={efforts().length} fallback={<span>—</span>}>
            <Select label={roleNames[item.role] + 'の推論強度'} value={policy().roles[item.role]?.efforts[item.row.id] ?? ''} disabled={locked()}
              options={[['', '既定'], ...efforts().map(value => [value, value] as const)]}
              change={effort => savePolicy(props.models, now => setEffort(now, item.role, item.row.id, effort))} />
          </Show>
        </div>;
      }
    }}</Show>}</Show>
  </SettingsPane>;
}

function Quota(props: SelectionProps & { row: Entry }) {
  const list = createMemo(() => {
    const team = props.models.data();
    const seen = new Set<string>();
    return props.row.rows.flatMap(route => {
      if (seen.has(route.executor)) return [];
      seen.add(route.executor);
      const quota = team?.providers?.find(item => item.id === route.executor)?.quota, credit = route.credit_allowance_status;
      const lines = [
        ...quota?.recovery_pending ? ['回復を確認中' + (quota.next_check_at ? '。次の確認は' + when(quota.next_check_at) : '')] : [],
        ...(quota?.windows ?? []).map(span => windowName(span.minutes, span.key) + ' ' + (span.used_ratio === null ? '使用率は不明' : Math.round(span.used_ratio * 100) + '%使用') +
          (span.resets_at ? '、' + when(span.resets_at) + 'にリセット' : '') + (span.rolls_over ? '、繰り越しあり' : '')),
        ...credit ? [(credit.open ? 'クレジットを利用できます' : 'クレジットは停止中（' + (credit.reason_label || credit.reason) + '）') + '。残り' + (credit.limit_usd ?? '不明') + ' USD、上限' + (credit.effective_cap_usd ?? '不明') + ' USD'] : [],
      ];
      return lines.length ? [routeName(route, [route]) + '：' + lines.join(' / ')] : [];
    });
  });
  return <Show when={list().length} fallback="記録なし"><For each={list()}>{line => <div>{line}</div>}</For></Show>;
}

function Benchmarks(props: { route: Model }) {
  const result = createQuery<Schema['BenchmarkHistory']>(() => '/api/model-benchmarks/' + encodeURIComponent(props.route.id));
  return <div class={css.item}><b>{routeDetail(props.route)}</b>
    <Show when={props.route.note}><p>{props.route.note}</p></Show>
    <ReadState busy={result.busy()} error={result.error()} retry={() => void result.reload()} />
    <Show when={result.data()}>{data => <For each={data().runs} fallback={<p>記録はありません。</p>}>{run =>
      <p>{date(run.created_at)} · {(roleNames as Record<string, string>)[run.use] ?? run.use} · {run.passed ?? '—'} / {run.total}に合格 · {benchmark[run.status] ?? run.status}</p>}</For>}</Show>
  </div>;
}
const benchmark: Record<string, string> = { completed: '完了', succeeded: '完了', running: '測定中', queued: '順番待ち', failed: '失敗', cancelled: '中止' };

function PriceForm(props: SelectionProps & { row: Entry; close: () => void }) {
  const expected = untrack(() => props.models.data()!.model_catalog);
  const kept = createKept<Partial<CatalogModel>>(() => props.screen, () => 'price:' + props.row.id, () => ({}), () => expected[props.row.id]);
  const edits = kept.value, setEdits = kept.set;
  const work = action();
  const value = <K extends keyof CatalogModel>(key: K) => (key in edits() ? edits()[key] : expected[props.row.id]![key]) as CatalogModel[K] | undefined;
  const number = (key: 'input_usd_per_1m' | 'output_usd_per_1m', text: string) => setEdits(old => ({ ...old, [key]: text.trim() === '' ? null : Number(text) }));
  function save() {
    const patch = edits(), id = props.row.id;
    function saved() { kept.clear(); void props.models.reload(); props.close(); }
    void work.run(kept.send(async () => {
      await saveSetting('agent_jobs.model_catalog', { expected, settings: { ...expected, [id]: { ...expected[id], ...patch } } });
    }), saved);
  }
  return <form class={[css.item, css.pb]} onSubmit={e => { e.preventDefault(); save(); }}>
    <kept.Notice />
    <div class={css.two}>
      <Labeled name="入力の料金（USD/100万トークン）"><input class={css.tin} type="number" min="0" step="any" placeholder="不明" value={value('input_usd_per_1m') ?? ''} onInput={e => number('input_usd_per_1m', e.currentTarget.value)} /></Labeled>
      <Labeled name="出力の料金（USD/100万トークン）"><input class={css.tin} type="number" min="0" step="any" placeholder="不明" value={value('output_usd_per_1m') ?? ''} onInput={e => number('output_usd_per_1m', e.currentTarget.value)} /></Labeled>
      <Labeled name="料金表のURL"><input class={css.tin} type="url" value={value('pricing_url') ?? ''} onInput={e => { const pricing_url = e.currentTarget.value; setEdits(old => ({ ...old, pricing_url })); }} /></Labeled>
      <Labeled name="料金の確認日"><SingleDateField label="料金の確認日" value={value('price_checked_at') ?? ''} onChange={price_checked_at => setEdits(old => ({ ...old, price_checked_at }))} /></Labeled>
    </div>
    <Show when={props.row.model.price_source || props.row.model.price_note}><p>{[props.row.model.price_source, props.row.model.price_note].filter(Boolean).join(' ')}</p></Show>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { kept.clear(); props.close(); }}>キャンセル</button>
      <button type="submit" class={css.go} disabled={work.busy() || !props.screen.online || !Object.keys(edits()).length}>{work.busy() ? '保存中…' : '保存'}</button>
    </div>
  </form>;
}
