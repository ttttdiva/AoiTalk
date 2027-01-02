import { createSignal, Show } from 'solid-js';

import { api, ApiError, json } from '../../../platform';
import { segment } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Field, Labeled, NumberField, Section, Select, Toggle } from '../../operations/parts';
import type { Connection } from './settingsLinks';
import { Note, StoreState, type ItemProps } from '../../operations/settingsShared';
import { admin, createSaved, type Saved } from '../../operations/settingsStore';

const root = '/api/agent-action-policies';
interface Constraints { search_urls: string[]; scan_interval_minutes: number; max_pages_per_scan: number; min_expected_profit: number; min_profit_per_hour: number }
interface Rules { constraints: Constraints; rate_limit: { window_seconds: number; max_actions: number } }
type Revision = Rules & { action_type: string; connection_id: string };
export interface Policy { id: string; version: number; state: string; current_revision: Revision | null }
/** 接続ごとに1つの応募条件。まだ無ければ policy は null。 */
export interface Application { policy: Policy | null }

const browser = 'AoiDotsが使うブラウザに接続できません。CrowdWorksにログインしてからやり直してください。';
const reasons: Record<string, string> = {
  organization_external_actions_denied: '組織の設定で、外部サービスの操作が許可されていません。', organization_runtime_disabled: '組織の設定で、AoiDotsの実行が止まっています。',
  action_policy_constraint_failed: '条件の値を確認してください。', bridge_disconnected: browser, browser_backend_unavailable: browser, browser_login_required: browser, bridge_offline: browser,
};
async function write(url: string, method: string, body: object) {
  try { return (await api<{ policy: Policy }>(url, json(method, body))).policy; } catch (reason) {
    if (reason instanceof ApiError && Object.hasOwn(reasons, reason.message)) throw new ApiError(422, reasons[reason.message]!);
    throw reason;
  }
}

export function createApplication(connection: () => string | undefined) {
  return createSaved<Application>(() => { const id = connection(); return id ? root + '?connection_id=' + segment(id) : undefined; }, async (url, signal) =>
    ({ policy: (await api<{ policies: Policy[] }>(url, { signal })).policies[0] ?? null }));
}

type Change = { constraints?: Partial<Constraints>; rate_limit?: Rules['rate_limit'] };
export function saveRules(store: Saved<Application>, next: Change) {
  store.change(({ policy }) => {
    const now = policy!.current_revision!;
    return { policy: { ...policy!, current_revision: { ...now, ...next, constraints: { ...now.constraints, ...next.constraints } } } };
  }, async (base, to) => {
    const { action_type, connection_id, constraints, rate_limit } = to.policy!.current_revision!;
    return { policy: await write(root + '/' + segment(base.policy!.id) + '/revisions', 'POST',
      { action_type, connection_id, constraints, rate_limit, expected_version: base.policy!.version, idempotency_key: crypto.randomUUID() }) };
  }, undefined, { label: '応募条件', display: '新しい条件' });
}
function run(store: Saved<Application>, on: boolean) {
  const state = on ? 'active' : 'paused';
  store.change(({ policy }) => ({ policy: { ...policy!, state } }), async (base, next) =>
    ({ policy: await write(root + '/' + segment(base.policy!.id), 'PATCH', { expected_version: base.policy!.version, state: next.policy!.state }) }), undefined, { label: '巡回と応募', display: on ? 'オン' : 'オフ' });
}
const start = (store: Saved<Application>, connection_id: string) => store.change(data => data, async () =>
  ({ policy: await write('/api/marketplace/crowdworks/setup', 'POST', { connection_id }) }));

const periods = [['86400', '1日間'], ['604800', '7日間'], ['2592000', '30日間']] as const;
export const searchUrls = (text: string) => [...new Set(text.split('\n').map(line => line.trim()).filter(Boolean))];
const crowdworks = (value: string) => { try { const url = new URL(value); return /^https?:$/.test(url.protocol) && /^(?:www\.)?crowdworks\.jp$/.test(url.hostname); } catch { return false; } };

export function ApplicationRules(props: ItemProps & { connection: Connection }) {
  const store = createApplication(() => admin(props.screen) ? props.connection.id : undefined);
  const [problem, setProblem] = createSignal('');
  const policy = () => store.data()?.policy;
  const rules = () => policy()?.current_revision;
  const off = () => !props.screen.online;
  const urls = () => rules()!.constraints.search_urls.join('\n');
  const field = (key: Exclude<keyof Constraints, 'search_urls'>, name: string, min: number, max: number) => <Field name={name}>
    <NumberField label={name} value={rules()!.constraints[key]} min={min} max={max} required disabled={off()} change={value => { if (value !== null) saveRules(store, { constraints: { [key]: value } }); }} /></Field>;
  const period = () => String(rules()!.rate_limit.window_seconds);
  return <Section title="応募条件">
    <Show when={admin(props.screen)} fallback={<Note>管理者専用</Note>}>
      <StoreState store={store} />
      <Show when={store.data()}><Show when={rules()} fallback={<>
        <Note>応募条件なし</Note>
        <div class={css.opts}><button type="button" class={css.btn} disabled={off() || store.busy()} onClick={() => start(store, props.connection.id)}>応募条件の作成</button></div></>}>
        <div class={css.form}>
          <Field name="巡回と応募">
            <Toggle on={policy()!.state === 'active'} label="巡回と応募" disabled={off() || store.busy()} change={on => run(store, on)} /></Field>
          {field('min_expected_profit', '最低利益（円）', 0, 1e9)}
          {field('min_profit_per_hour', '最低時給（円）', 0, 1e9)}
          <Field name="応募上限（確認待ちと応募済み）">
            <div class={css.opts}><Select label="応募上限の期間" value={period()} disabled={off()}
              options={periods.some(([key]) => key === period()) ? periods : [...periods, [period(), (+period() / 3600).toLocaleString() + '時間']]}
              change={value => saveRules(store, { rate_limit: { ...rules()!.rate_limit, window_seconds: +value } })} />
            <NumberField label="応募上限" value={rules()!.rate_limit.max_actions} min={1} max={10_000} required small disabled={off()}
              change={value => { if (value !== null) saveRules(store, { rate_limit: { ...rules()!.rate_limit, max_actions: value } }); }} /></div></Field>
          {field('scan_interval_minutes', '巡回間隔（分）', 30, 1440)}
          {field('max_pages_per_scan', '1回のページ数', 1, 20)}
        </div>
        <div style={{ 'margin-block': '14px' }}><Labeled name="検索URL">
          <textarea class={css.tin} rows={2} spellcheck="false" value={urls()} disabled={off()} onChange={e => {
            const list = searchUrls(e.currentTarget.value);
            const bad = !list.length ? '検索URLを1件以上入力してください。' : list.length > 20 ? '検索URLは20件までです。' : list.every(crowdworks) ? '' : 'CrowdWorksの検索URLを入力してください。';
            setProblem(bad);
            if (!bad && list.join('\n') !== urls()) saveRules(store, { constraints: { search_urls: list } });
          }} /></Labeled>
          <Show when={problem()}><p class={css.none} role="alert">{problem()}</p></Show></div>
      </Show></Show>
    </Show>
  </Section>;
}
