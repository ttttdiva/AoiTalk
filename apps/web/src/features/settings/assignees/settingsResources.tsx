import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';

import { api, autonomous, json, type ScreenProps } from '../../../platform';
import { action, createLiveRefresh, createQuery, operationKey } from '../../operations/async';
import { date, duration, segment, since, span, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { MainHead, MainScroll } from '../../operations/Frame';
import { Confirm, Facts, Field, Labeled, Section, Select, toneClass, Toggle, type Tone } from '../../operations/parts';
import { Note, SettingsPane, when, type ItemProps } from '../../operations/settingsShared';
import { admin } from '../../operations/settingsStore';
import { CloudWorkspaces } from './CloudWorkspaces';
import { ActionState, ReadState } from '../../operations/shared';
import look from './settingsResources.module.css';

export type Resource = Schema['ResourceView'];
type Hold = Schema['Hold'];
type Waiter = Schema['Waiter'];
type Snapshot = Schema['ResourceList'];
export type Resources = ReturnType<typeof createResources>;
export interface ResourceProps extends ItemProps { resources: Resources }

/** 仕事に割り当てる単位。台帳の行は消さずに rows に全部残し、row をその代表にする。 */
type UnitKind = 'host' | 'gpu' | 'browser' | 'desktop' | 'phone' | 'emulator' | 'vm';
export interface Unit { key: string; kind: UnitKind; row: Resource; rows: readonly Resource[] }

const kinds: Record<UnitKind, string> = {
  host: 'CPU・メモリ', gpu: 'GPU', browser: 'ブラウザ', desktop: 'デスクトップ', phone: 'スマートフォン', emulator: 'エミュレーター', vm: 'VM',
};
const sections: readonly (readonly [string, readonly UnitKind[]])[] = [
  ['このPC', ['host', 'gpu', 'browser', 'desktop']], ['スマートフォン', ['phone']], ['エミュレーター', ['emulator']], ['VM', ['vm']],
];
const order = sections.flatMap(([, list]) => list);
const icons: Record<UnitKind, string> = {
  host: 'M7 7h10v10H7zM10.5 10.5h3v3h-3zM9.5 3v4m5-4v4m-5 10v4m5-4v4M3 9.5h4m-4 5h4m10-5h4m-4 5h4',
  gpu: 'M3 4v16M3 6h18v11H3M7 17v3h7v-3M15 14.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM7 10h2m-2 3h2',
  browser: 'M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zM3 9h18M6 6.5h.01M9 6.5h.01',
  desktop: 'M4 4h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zM12 16v4m-4 0h8',
  phone: 'M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM11 18.5h2',
  emulator: 'M11 17H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v2M7 21h4M16 10h4a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1z',
  vm: 'M7 18.5a4.5 4.5 0 0 1-.5-9A6 6 0 0 1 18 9a4.8 4.8 0 0 1-.5 9.5zM10 12l2 1.2 2-1.2M12 13.2V16',
};
function UnitIcon(props: { kind: UnitKind }) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d={icons[props.kind]} /></svg>;
}

/** サーバーが、端末自身の製造番号の一致で確かめた時だけ付ける項目。 */
const sameDevice = '同一端末';
const returning = '返却の確認中';
const known = (row: Resource, name: string) => { const value = row.specs?.[name]; return value && value !== '未取得' ? value : ''; };
const reading = (row: Resource, name: string) => { const value = parseFloat(known(row, name)); return Number.isFinite(value) ? value : undefined; };
const isVm = (row: Resource) => row.kind.endsWith('_vm');
const measured = (row: Resource) => ['cpu', 'gpu', 'ram'].includes(row.kind);
const target = (row: Resource) => row.id.replace(/^[a-z_]+:/u, '');

function unitKind(row: Resource): UnitKind {
  switch (row.kind) {
    case 'cpu': case 'ram': return 'host';
    case 'gpu': case 'browser': case 'desktop': return row.kind;
    case 'device': return target(row).startsWith('emulator-') || known(row, '種別') === 'エミュレーター' || /^sdk_g?phone/u.test(row.name) ? 'emulator' : 'phone';
    default: return 'vm';
  }
}
/** 代表は、CPU と、使用中・接続中・待ちのある接続先の順に選ぶ。 */
const weight = (row: Resource) => (row.kind === 'cpu' ? 8 : 0) + (row.holders.length ? 4 : 0) + (row.state !== 'offline' ? 2 : 0) + (row.queue.length ? 1 : 0);
export function resourceUnits(rows: readonly Resource[]): Unit[] {
  const found = new Map<string, Unit>();
  for (const row of rows) {
    const kind = unitKind(row), same = kind === 'phone' ? known(row, sameDevice) : '';
    const key = kind === 'host' ? 'host:' + target(row) : same ? 'phone:' + same : row.id;
    const unit = found.get(key);
    found.set(key, unit ? { ...unit, rows: [...unit.rows, row], row: weight(row) > weight(unit.row) ? row : unit.row } : { key, kind, row, rows: [row] });
  }
  return [...found.values()].sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
}
export const firstResource = (data: Snapshot | undefined) => data && resourceUnits(data.resources)[0]?.row.id;

/** 新しい仕事を1件入れられるか。計測した負荷と予約の両方を引いた残りで見る。 */
function room(row: Resource) {
  const cap = row.capacity;
  if (!cap || cap.slots_used == null) return false;
  if (row.kind === 'gpu' && cap.vram_total_mb != null && (cap.vram_used_mb ?? cap.vram_total_mb) >= cap.vram_total_mb) return false;
  const left = cap.slots_total - cap.slots_used;
  return (row.kind === 'ram' ? left > 0 : left >= 1) || (cap.free_subagent_slots ?? 0) > 0;
}
/** 予約は残っているが、使い終わったかどうかを確かめられていない。 */
const unsure = (row: Resource) => row.state === 'stale' || row.holders.some(hold => hold.stale);
type State = readonly [text: string, tone: Tone, rank: number];
function rowState(row: Resource): State {
  if (row.paused) return ['利用停止中', undefined, 0];
  if (unsure(row)) return row.holders.some(hold => hold.stale && hold.stale_reason !== returning) ? ['応答を確認できません', 'bad', 1] : ['返却の確認待ち', 'wait', 1];
  if (row.state === 'offline') return measured(row) ? ['計測待ち', undefined, 2] : row.holders.length ? ['使用中・未接続', 'wait', 2] : ['未接続', undefined, 2];
  if (row.state === 'free') return isVm(row) ? ['設定済・接続未確認', undefined, 5] : [row.kind === 'device' ? '接続中・空き' : '空き', 'ok', 5];
  if (row.state === 'in_use' && room(row)) return ['空きあり', 'ok', 4];
  if (row.holders.length) return [row.state === 'full' ? '満杯' : '使用中', 'wait', 3];
  return [isVm(row) ? '空き枠なし' : 'AoiTalk以外が使用中', 'wait', 3];
}
export const resourceState = (row: Resource) => rowState(row)[0];
export function unitState(unit: Unit): State {
  const paused = unit.rows.filter(row => row.paused);
  if (unit.kind === 'host' && paused.length && paused.length < unit.rows.length) return [paused.map(part).join('・') + 'は利用停止中', undefined, 0];
  if (paused.length) return rowState(paused[0]!);
  return unit.kind === 'host' ? unit.rows.map(rowState).reduce((a, b) => b[2] < a[2] ? b : a) : rowState(unit.row);
}

const endings: Record<Schema['HistoryEntry']['end'], string> = {
  released: '返却済み', expired: '期限切れ', auto_released_stale: '自動返却', force_released: '強制返却', in_use: '使用中', confirming: '返却を確認中',
};
const base = (id: string) => '/api/resources/' + segment(id);
const hide = (name: string) => name.replace(/(?:user:)?[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}/gi, '利用者');
export const personName = (person: Hold['holder']) => person.kind === 'agent' && person.id ? hide(person.name) :
  'AoiTalk以外' + (person.id && person.name ? '（' + hide(person.name) + '）' : '');
const workTitle = (row: Pick<Hold, 'card' | 'task' | 'holder'>) => row.card?.title ?? row.task?.title ?? personName(row.holder);
const waitTitle = (wait: Waiter) => wait.card?.title ?? wait.task?.title ?? personName(wait.waiter);

const plainName = (name: string) => name === '管理 Chromium' ? '専用ブラウザ' : /^sdk_g?phone/u.test(name) ? 'エミュレーター' : name.replace(/_/gu, ' ');
/** 同じ名前の端末は、接続先の名前を付けて見分ける。 */
export function resourceName(row: Resource, all: readonly Resource[] = []) {
  const name = plainName(row.name), short = target(row).replace(/^emulator-/u, '').replace(/\._.*$/u, '');
  return name === 'エミュレーター' || all.some(other => other.id !== row.id && other.name === row.name) ? name + '（' + short + '）' : name;
}
const unitName = (unit: Unit, all: readonly Unit[]) => unit.kind === 'host' ? kinds.host : resourceName(unit.row, all.map(other => other.row));
/** まとめた中の1行の名前。 */
const part = (row: Resource) => row.kind === 'cpu' ? 'CPU' : row.kind === 'ram' ? 'メモリ' : target(row);
/** 記録の日時は世界時なので、この端末の時刻に直す。 */
const specText = (value: string) => /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC$/u.test(value) ? date(value.replace(' UTC', 'Z').replace(' ', 'T')) : value;

const gib = (mib: number) => (mib / 1024).toFixed(1);
const count = (value: number) => Number(value.toFixed(2)).toLocaleString();
type Gauge = { title: string; text: string; ratio?: number | undefined };
/** 実測。予約の量は混ぜない。 */
function usage(row: Resource): Gauge[] {
  const load = reading(row, '使用率'), cap = row.capacity;
  const loaded = (title: string): Gauge => ({ title, text: load === undefined ? '未計測' : '使用 ' + load + '%', ratio: load === undefined ? undefined : load / 100 });
  if (row.kind === 'cpu') return [loaded('CPU')];
  if (row.kind === 'ram') {
    const total = reading(row, 'RAM'), free = reading(row, 'RAM 利用可能');
    return [{ title: 'メモリ', text: total && free !== undefined ? '空き ' + free.toFixed(1) + ' / ' + total.toFixed(1) + ' GiB' : '未計測',
      ratio: total && free !== undefined ? 1 - free / total : undefined }];
  }
  if (row.kind !== 'gpu') return [];
  const total = cap?.vram_total_mb, used = cap?.vram_used_mb;
  return [...(total ? [{ title: 'VRAM', text: (used == null ? '未計測' : '空き ' + gib(Math.max(0, total - used))) + ' / ' + gib(total) + ' GiB', ratio: used == null ? undefined : used / total }] : []), loaded('負荷')];
}
/** AoiTalk が貸し出した量。ほかのアプリの負荷は含めない。 */
function leases(row: Resource): Gauge[] {
  const cap = row.capacity;
  if (!cap) return [];
  const slots = (title: string, used: number | null | undefined, total: number): Gauge =>
    ({ title, text: (used == null ? '—' : count(used)) + ' / ' + count(total) + '枠', ratio: used == null || !total ? undefined : used / total });
  const held = row.holders.reduce((sum, hold) => sum + (hold.uses?.slots ?? 0), 0);
  if (row.kind === 'cpu') return [slots('CPU', held, cap.slots_total)];
  if (row.kind === 'ram') return [{ title: 'メモリ', text: gib(held) + ' / ' + gib(cap.slots_total) + ' GiB', ratio: held / cap.slots_total }];
  if (row.kind === 'gpu') {
    const memory = cap.vram_parts.reduce((sum, item) => sum + (item.kind === 'work' ? item.mb : 0), 0);
    return [slots('GPU', held, cap.slots_total), ...(memory && cap.vram_total_mb ? [{ title: 'VRAM', text: gib(memory) + ' / ' + gib(cap.vram_total_mb) + ' GiB', ratio: memory / cap.vram_total_mb }] : [])];
  }
  if (cap.subagent_slots == null) return [slots('枠', cap.slots_used, cap.slots_total)];
  return [slots('親枠', cap.slots_used, cap.slots_total), slots('子枠', cap.used_subagent_slots, cap.subagent_slots)];
}
function amounts(value: Schema['Amounts'] | null | undefined, row: Resource) {
  if (!value || row.mode !== 'capacity' && !value.vram_mb) return '';
  const slots = row.mode === 'capacity' && value.slots ? row.kind === 'ram' ? 'メモリ ' + gib(value.slots) + ' GiB' : (row.kind === 'cpu' ? 'CPU ' : '') + count(value.slots) + '枠' : '';
  return [slots, value.vram_mb ? 'VRAM ' + gib(value.vram_mb) + ' GiB' : ''].filter(Boolean).join('、');
}

/** 1つの仕事が CPU とメモリの両方を予約している時は、1件にまとめる。 */
type Entry<T> = { key: string; row: Resource; item: T; amounts: string };
function entries<T>(unit: Unit, list: (row: Resource) => readonly T[], id: (item: T) => string, need: (item: T) => Schema['Amounts'] | null | undefined) {
  const found = new Map<string, Entry<T>>();
  for (const row of unit.rows) for (const [index, item] of list(row).entries()) {
    const key = id(item) || row.id + '#' + index, text = amounts(need(item), row), old = found.get(key);
    found.set(key, old ? { ...old, amounts: [old.amounts, text].filter(Boolean).join('、') } : { key, row, item, amounts: text });
  }
  return [...found.values()];
}
const holdsOf = (unit: Unit) => entries(unit, row => row.holders, hold => hold.hold_id, hold => hold.uses);
const waitsOf = (unit: Unit) => entries(unit, row => row.queue, wait => wait.request_id, wait => wait.needs);

/** 設定を開いている間だけ読む。リソースの画面では5秒ごと、一覧の要約だけなら30秒ごと。 */
export function createResources(screen: () => ScreenProps, open: () => boolean) {
  const data = createQuery<Snapshot>(() => screen().online ? '/api/resources' : undefined, undefined, false);
  const refresh = () => { if (!data.busy()) void data.reload(); };
  createLiveRefresh(() => screen().online && open(), refresh, 5000);
  createLiveRefresh(() => screen().online && !open(), refresh, 30_000);
  return { ...data, refresh };
}
export function resourceSummary(data: Snapshot | undefined) {
  if (!data) return '';
  const units = resourceUnits(data.resources), stale = units.filter(unit => unit.rows.some(unsure));
  return '使用中' + units.filter(unit => !stale.includes(unit) && unit.rows.some(row => row.holders.length)).length + ' · 待ち' + data.summary.waiting + ' · 応答なし' + stale.length;
}

function ReadLine(props: ResourceProps) {
  return <>
    <Show when={!props.screen.online}><p class={css.none} role="status">オフラインのため、今の状態を確認できません。</p></Show>
    <ReadState busy={props.resources.busy()} error={props.resources.error()} retry={() => void props.resources.reload()} present={!!props.resources.data()} />
  </>;
}

function UnitCard(props: { unit: Unit; name: string; now: string; current: boolean; open: () => void }) {
  const state = () => unitState(props.unit);
  const holds = () => holdsOf(props.unit), waits = () => waitsOf(props.unit);
  const facts = () => {
    const { kind, row, rows } = props.unit;
    if (kind === 'host') return known(row, 'CPU');
    if (kind === 'phone' || kind === 'emulator') return [known(row, 'OS'), known(row, 'バッテリー'), rows.length > 1 && '接続先' + rows.length + '件'].filter(Boolean).join(' · ');
    if (kind !== 'gpu' && kind !== 'vm') return '';
    const slots = leases(row).filter(item => item.text.endsWith('枠')).map(item => (['親枠', '子枠'].includes(item.title) ? item.title + ' ' : '') + item.text).join(' · ');
    return slots && '割り当て ' + slots;
  };
  const first = () => (holds().find(({ item }) => item.stale) ?? holds()[0])?.item;
  const quiet = () => first()?.stale ? '最後の応答から' + duration(first()!.last_heartbeat_at, props.now) : '';
  return <button type="button" class={look.unit} aria-current={props.current ? 'true' : undefined} onClick={() => props.open()}>
    <UnitIcon kind={props.unit.kind} />
    <strong>{props.name}</strong>
    <span class={look.state} data-tone={state()[1]}>{state()[0]}</span>
    <For each={props.unit.rows.flatMap(usage)} keyed={item => item.title}>{item => <span class={look.gauge}>
      <span>{item().title}</span><span>{item().text}</span>
      <Show when={item().ratio !== undefined}><span class={look.bar} aria-hidden="true"><i style={{ width: Math.min(100, Math.max(0, (item().ratio ?? 0) * 100)) + '%' }} /></span></Show>
    </span>}</For>
    <Show when={facts()}>{text => <span class={look.line}>{text()}</span>}</Show>
    <Show when={first()}>{hold => <span class={look.line}>{hold().stale ? '予約 ' : '使用中 '}<b>{workTitle(hold())}</b>{holds().length > 1 ? ' 他' + (holds().length - 1) + '件' : ''}</span>}</Show>
    <Show when={quiet()}>{text => <span class={look.line}>{text()}</span>}</Show>
    <Show when={waits()[0]}>{wait => <span class={look.line}>待機{waits().length}件 <b>{waitTitle(wait().item)}</b></span>}</Show>
  </button>;
}

export function ResourcesMain(props: ResourceProps & { shown: string | undefined }) {
  const units = createMemo(() => resourceUnits(props.resources.data()?.resources ?? []));
  const now = () => props.resources.data()?.generated_at ?? '';
  return <>
    <MainHead back="項目の一覧" onBack={() => props.go()} title="リソース" />
    <MainScroll>
      <Show when={props.resources.data()?.can_manage && autonomous(props.screen.capabilities) && props.screen.online}><CloudWorkspaces /></Show>
      <ReadLine {...props} />
      <For each={sections.filter(([, list]) => units().some(unit => list.includes(unit.kind)))}>{([name, list]) => <Section title={name}><div class={look.grid}>
        <For each={units().filter(unit => list.includes(unit.kind))} keyed={unit => unit.key}>{unit => <UnitCard unit={unit()} name={unitName(unit(), units())} now={now()}
          current={unit().rows.some(row => row.id === props.shown)} open={() => props.go('resources', unit().row.id)} />}</For>
      </div></Section>}</For>
    </MainScroll>
  </>;
}

function Meter(props: { item: Gauge }) {
  return <div><p><span>{props.item.title}</span><span>{props.item.text}</span></p>
    <Show when={props.item.ratio !== undefined}><progress aria-label={props.item.title} value={Math.min(1, Math.max(0, props.item.ratio ?? 0))} max={1} /></Show></div>;
}

function CardLink(props: ResourceProps & { row: Pick<Hold, 'card' | 'task'> }) {
  return <>
    <Show when={autonomous(props.screen.capabilities) && props.row.card?.id}>{id => <button type="button" class={css.btn} onClick={() => props.screen.navigate('work', id())}>チャットを開く</button>}</Show>
    <Show when={props.row.task?.id}>{id => <button type="button" class={css.btn} onClick={() => props.screen.navigate('tasks', id())}>タスクを開く</button>}</Show>
  </>;
}

/** 実測した VRAM の内訳。予約だけの量は入れない。 */
function MemoryParts(props: { row: Resource }) {
  const models = () => props.row.capacity?.vram_parts.filter(item => item.kind === 'model_resident') ?? [];
  const rest = () => (props.row.capacity?.vram_used_mb ?? 0) - models().reduce((sum, item) => sum + item.mb, 0);
  return <Show when={props.row.capacity?.vram_used_mb != null}>
    <For each={models()}>{item => <p class={css.dimt}><span>常駐モデル {hide(item.label)}</span><span>{gib(item.mb)} GiB</span></p>}</For>
    <Show when={rest() > 0}><p class={css.dimt}><span>{models().length ? 'そのほかの使用' : '使用'}</span><span>{gib(rest())} GiB</span></p></Show>
  </Show>;
}

export function ResourceDetail(props: ResourceProps & { unit: Unit; data: Snapshot }) {
  const [releasing, setReleasing] = createSignal('');
  const [cancelling, setCancelling] = createSignal('');
  const work = action();
  const manager = () => (props.data.can_manage ?? admin(props.screen)) && autonomous(props.screen.capabilities);
  const locked = () => work.busy() || !props.screen.online;
  const state = () => unitState(props.unit);
  const row = () => props.unit.row;
  const actual = () => props.unit.rows.flatMap(usage);
  const lent = () => (props.unit.kind === 'host' ? props.unit.rows : [row()]).flatMap(leases);
  const specs = () => Object.entries(Object.assign({}, ...(props.unit.kind === 'host' ? props.unit.rows : [row()]).map(item => item.specs)) as Record<string, string>).filter(([name]) => name !== sameDevice);
  function send(id: string, path: string, body: object, done?: () => void) {
    if (locked()) return;
    const url = base(id) + path;
    function sent() { done?.(); void props.resources.reload(); }
    void work.run(() => api(url, json('POST', body)), sent);
  }
  /** 止める時は代表の行だけで足りる（同じ端末の別の接続先はサーバーが貸さない）。CPU とメモリは両方を止める。 */
  function assign(on: boolean) {
    if (locked()) return;
    const ids = (on ? props.unit.rows.filter(item => item.paused) : props.unit.kind === 'host' ? props.unit.rows.filter(item => !item.paused) : [row()]).map(item => item.id);
    const reload = props.resources.reload;
    void work.run(async () => {
      try { for (const id of ids) await api(base(id) + '/pause', json('POST', { paused: !on })); }
      finally { void reload(); }
    }, () => undefined);
  }
  return <>
    <Facts rows={[
      ['状態', <span class={toneClass(state()[1])}>{state()[0]}</span>],
      ['種類', kinds[props.unit.kind]],
      ['利用方式', (row().mode === 'exclusive' ? '排他利用' : '容量共有') + (isVm(row()) ? '（画面操作専用）' : '')],
      ['説明', row().subtitle ? hide(row().subtitle) : ''],
      ['前回の使用', row().last_used && !row().holders.length ? hide(row().last_used!.holder_name) + ' · ' + when(row().last_used!.ended_at) + 'まで' : ''],
    ]} />
    <Show when={manager()}><div class={css.form}><Field name="新規割り当て">
      <Toggle on={!props.unit.rows.some(item => item.paused)} label="新規割り当て" disabled={locked()} change={assign} /></Field></div></Show>
    <Show when={actual().length}><Section title="実測"><div class={css.meters}>
      <For each={actual()} keyed={item => item.title}>{item => <Meter item={item()} />}</For>
      <MemoryParts row={row()} />
    </div></Section></Show>
    <Show when={lent().length}><Section title="割り当て"><div class={css.meters}><For each={lent()} keyed={item => item.title}>{item => <Meter item={item()} />}</For></div></Section></Show>
    <ActionState state={work} />
    <Section title="使用中の仕事">
      <For each={holdsOf(props.unit)} keyed={entry => entry.key} fallback={<p class={css.dimt}>{state()[0] === 'AoiTalk以外が使用中' ? 'AoiTalk以外で使われています。' : 'ありません。'}</p>}>{entry => {
        const hold = () => entry().item;
        return <div class={css.item}>
          <b>{workTitle(hold())}</b>
          <Show when={hold().card || hold().task ? personName(hold().holder) : ''}>{text => <p>{text()}</p>}</Show>
          <p>{['予約から' + duration(hold().acquired_at, props.data.generated_at), '最終応答 ' + when(hold().last_heartbeat_at), hold().max_hold_seconds && '上限' + span(hold().max_hold_seconds! * 1000),
            entry().amounts].filter(Boolean).join(' · ')}</p>
          <Show when={hold().stale}><p class={hold().stale_reason === returning ? look.wait : css.bd}>{(hold().stale_reason || '応答がありません') + ' · 最後の応答から' + duration(hold().last_heartbeat_at, props.data.generated_at)}</p></Show>
          <Show when={releasing() === entry().key} fallback={<div class={css.opts}><CardLink {...props} row={hold()} />
            <Show when={manager()}><button type="button" class={[css.btn, css.dn]} disabled={locked()} onClick={() => { work.clear(); setReleasing(entry().key); }}>強制返却</button></Show></div>}>
            <Release {...props} row={entry().row} hold={hold()} close={() => setReleasing('')} done={text => { setReleasing(''); work.setNotice(text); void props.resources.reload(); }} />
          </Show>
        </div>;
      }}</For>
    </Section>
    <Section title="待機中の仕事">
      <For each={waitsOf(props.unit)} keyed={entry => entry.key} fallback={<p class={css.dimt}>ありません。</p>}>{entry => {
        const wait = () => entry().item;
        return <div class={css.item}>
          <b>{props.unit.rows.length > 1 ? '' : wait().position + '. '}{waitTitle(wait())}</b>
          <p>{[wait().card || wait().task ? personName(wait().waiter) : '', wait().reason_text, when(wait().requested_at) + 'から' + (span(Date.parse(props.data.generated_at) - Date.parse(wait().requested_at)) || since(wait().requested_at))].filter(Boolean).join(' · ')}</p>
          <Show when={entry().amounts}>{text => <p>{text()}</p>}</Show>
          <Show when={wait().request_id}><div class={css.opts}>
            <Show when={manager()}><span class={css.dimt}>優先度 {wait().priority}{wait().aged_priority ? '（待ち時間で繰り上げ中）' : ''}</span>
              <For each={[1, -1]}>{delta => <button type="button" class={css.btn} disabled={locked() || Math.abs(wait().priority + delta) > 100}
                onClick={() => send(entry().row.id, '/queue/' + segment(wait().request_id) + '/priority', { priority: wait().priority + delta })}>{delta > 0 ? '上げる' : '下げる'}</button>}</For></Show>
            <CardLink {...props} row={wait()} />
            <Show when={wait().can_cancel}><button type="button" class={[css.btn, css.dn]} disabled={locked()} onClick={() => setCancelling(wait().request_id)}>取り消す</button></Show>
          </div></Show>
          <Show when={cancelling() && cancelling() === wait().request_id}><Confirm text="この仕事の順番待ちを取り消しますか？" yes="取り消す" busy={locked()} cancel={() => setCancelling('')}
            run={() => send(entry().row.id, '/queue/' + segment(wait().request_id) + '/cancel', {}, () => setCancelling(''))} /></Show>
        </div>;
      }}</For>
    </Section>
    <Show when={props.unit.kind === 'phone' && props.unit.rows.length > 1}><Section title="接続先の記録"><div class={css.tb}>
      <For each={props.unit.rows} keyed={item => item.id}>{item => <div class={[css.li, look.link]}><b>{target(item())}</b><span>{resourceState(item())}</span></div>}</For>
    </div></Section></Show>
    <Show when={specs().length}><Section title="スペック"><Facts rows={specs().map(([name, value]) => [name, value ? specText(value) : '未取得'] as const)} /></Section></Show>
    <History {...props} unit={props.unit} />
  </>;
}

function Release(props: ResourceProps & { row: Resource; hold: Hold; close: () => void; done: (text: string) => void }) {
  const [reason, setReason] = createSignal('');
  const [checked, setChecked] = createSignal(false);
  const work = action(), key = operationKey();
  const needs = () => props.hold.can_confirm_finished;
  function release() {
    if (!props.screen.online || !reason().trim() || needs() && !checked()) return;
    const id = props.hold.hold_id, url = base(props.row.id) + '/holds/' + segment(id) + '/force-release', text = reason().trim(), finished = needs();
    function released(result: Schema['ExternalResourceRequest']) {
      if (result.id !== id) { work.setError('返却する仕事を確認できませんでした。再取得してください。'); return; }
      key.clear();
      props.done(result.state === 'released' ? '返却しました。' : '返却を受け付けました。使用が終わったか確認しています。');
    }
    void work.run(() => api<Schema['ExternalResourceRequest']>(url, json('POST', {
      operation_id: key.claim([url, text, finished]), reason: text, ...(finished && { confirmed_finished: true }),
    })), released);
  }
  return <form class={css.fieldset} onSubmit={e => { e.preventDefault(); release(); }}>
    <p class={css.none}>実行中の作業が中断されることがあります。</p>
    <Labeled name="理由"><input class={css.tin} required maxlength={256} value={reason()} disabled={work.busy()} onInput={e => setReason(e.currentTarget.value)} /></Labeled>
    <Show when={needs()}><label class={css.ck}><input type="checkbox" required checked={checked()} disabled={work.busy()} onChange={e => setChecked(e.currentTarget.checked)} />この仕事が終わっていることを確認しました</label></Show>
    <ActionState state={work} />
    <div class={css.opts}><button type="button" class={css.btn} disabled={work.busy()} onClick={() => props.close()}>キャンセル</button>
      <button type="submit" class={[css.btn, css.dn]} disabled={work.busy() || !props.screen.online || !reason().trim() || needs() && !checked()}>強制返却する</button></div>
  </form>;
}

/** 履歴は台帳の行ごとに残っているので、まとめた時も行を選んで全部読める。 */
function History(props: ResourceProps & { unit: Unit }) {
  const [hours, setHours] = createSignal<'1' | '24' | '168' | '720'>('24');
  const [chosen, setChosen] = createSignal('');
  const id = createMemo(() => props.unit.rows.some(row => row.id === chosen()) ? chosen() : props.unit.row.id);
  const rows = createQuery<Schema['HistoryEntry'][]>(() => base(id()) + '/history?hours=' + hours());
  const holders = createMemo(() => props.unit.rows.flatMap(row => row.holders.map(hold => hold.hold_id)).join());
  createEffect(holders, (now, before) => { if (before !== undefined && now !== before && !rows.busy()) void rows.reload(); });
  return <Section title="利用履歴">
    <div class={css.opts}>
      <Show when={props.unit.rows.length > 1}><Select label="利用履歴の対象" value={id()} options={props.unit.rows.map(row => [row.id, part(row)] as const)} change={setChosen} /></Show>
      <Select label="利用履歴の期間" value={hours()} options={[['1', '1時間'], ['24', '24時間'], ['168', '7日間'], ['720', '30日間']]} change={setHours} />
    </div>
    <ReadState busy={rows.busy()} error={rows.error()} retry={() => void rows.reload()} present={!!rows.data()} />
    <Show when={rows.data()}>{list => <div class={css.tb} style={{ 'margin-top': '8px' }}>
      <For each={list()} keyed={entry => entry.hold_id} fallback={<p class={css.dimt}>この期間の記録はありません。</p>}>{entry => <div class={[css.li, css.hs]}>
        <span>{when(entry().acquired_at)}</span><b class={entry().end === 'released' ? css.ok : ['expired', 'force_released'].includes(entry().end) ? css.bd : undefined}>{endings[entry().end]}</b>
        <span>{[personName(entry().holder), entry().released_at ? when(entry().released_at) + 'まで（' + span(entry().held_seconds * 1000) + '）' : span(entry().held_seconds * 1000)].join(' · ')}</span>
        <Show when={entry().card ?? entry().task}>{named => <p>
          <Show when={entry().card && autonomous(props.screen.capabilities)} fallback={named().title}><button type="button" class={css.lnk} onClick={() => props.screen.navigate('work', entry().card!.id)}>{named().title} ›</button></Show></p>}</Show>
      </div>}</For></div>}</Show>
  </Section>;
}

export function ResourcePane(props: ResourceProps & { shown: string | undefined }) {
  const units = createMemo(() => resourceUnits(props.resources.data()?.resources ?? []));
  const unit = createMemo(() => units().find(item => item.rows.some(row => row.id === props.shown)));
  return <Show when={props.shown}><SettingsPane item="resources" title={unit() ? unitName(unit()!, units()) : 'リソース'} go={props.go}>
    <ReadLine {...props} />
    <Show when={props.id && props.resources.data() && !unit()}><Note>このリソースは見つかりません。</Note></Show>
    <Show when={unit()?.key} keyed>{_key => <ResourceDetail {...props} unit={unit()!} data={props.resources.data()!} />}</Show>
  </SettingsPane></Show>;
}
