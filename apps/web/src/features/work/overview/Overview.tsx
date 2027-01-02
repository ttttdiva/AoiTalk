import { brief } from '../brief';
import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { Icon } from '../../../Icon';
import type { ScreenProps } from '../../../platform';
import { createLiveRefresh, createQuery } from '../../operations/async';
import { clock, isToday, moment } from '../../operations/domain';
import type { Schema } from '../api';
import { Controls } from '../Board';
import board from '../Board.module.css';
import { groupChats, labels } from '../boardData';
import { displayName, Faces, MemberLogo } from '../Face';
import { Failed } from '../Failed';
import { markOf, StateMark, summary, word } from '../Status';
import { chatTime } from '../Time';
import { ending, laneTime, partsOf, tracks, windowOf, within, type Lane, type Part, type Track, type Window } from './lanes';
import { panes, spans, type View } from './view';
import css from './Overview.module.css';

type Props = { screen: ScreenProps; view: View; shown: boolean };

/** すべてのチャットをまとめて見せる。いまの状態、時間の流れ、道具の記録。 */
export function Overview(props: Props) {
  let tabs!: HTMLDivElement;
  return <aside class={css.pane} aria-label="仕事の流れ">
    <header class={css.header}>
      <div ref={tabs} role="group" aria-label="表示"><For each={panes}>{([key, title]) =>
        <button type="button" aria-pressed={props.view.pane() === key ? 'true' : 'false'} onClick={() => props.view.setPane(key)}>{title}</button>}</For></div>
      <button type="button" class={css.close} aria-label="閉じる" title="閉じる" onClick={() => props.view.toggle()}><Icon name="close" /></button>
    </header>
    <div class={css.body}>
      <Show when={props.view.pane() === 'now'}><Now {...props} /></Show>
      <Show when={props.view.pane() === 'line'}><Timeline {...props} /></Show>
      <Show when={props.view.pane() === 'log'}><Log {...props} /></Show>
    </div>
  </aside>;
}

function Title(props: { screen: ScreenProps; view: View; id: string; title: string; status?: string }) {
  return <button type="button" class={css.title} title={brief(props.title)} aria-label={brief(props.title) + (props.status ? '（' + props.status + '）' : '')}
    onClick={() => { props.screen.navigate('work', props.id); if (!props.screen.dotsDrawer) props.view.reveal(); }}>{brief(props.title)}</button>;
}

/* ---- 実行中 ---- */
function Now(props: Props) {
  const work = () => props.screen.work!;
  const groups = createMemo(() => groupChats(props.view.chats(), new Date().toDateString(), ''));
  const people = () => props.view.chats().reduce((n, row) => n + (row.members?.filter(m => m.state === 'running').length ?? 0), 0);
  const names = { ...labels, running: '実行中' };
  return <>
    <div class={board.tools}><Controls screen={props.screen} running={people()} /></div>
    <For each={(['running', 'blocked', 'queued', 'finished'] as const)}>{key =>
      <Show when={key === 'running' || groups()[key].length}><section class={css.group}>
        <h3>{names[key]} <span>{groups()[key].length}</span></h3>
        <For each={groups()[key]} keyed={row => row.id} fallback={<p class={css.none}>なし</p>}>{row => <div class={css.row}>
          <div class={css.head}>
            <StateMark state={markOf(row(), work().paused())} />
            <Title screen={props.screen} view={props.view} id={row().id} title={row().title} status={word(row(), work().paused())} />
            <Faces members={row().members ?? []} />
            <time>{row().finished_at ? moment(row().finished_at) : chatTime(row().updated_at)}</time>
          </div>
          <Show when={summary(row(), work().paused())}>{line => <p title={brief(line())}>{brief(line())}</p>}</Show>
        </div>}</For>
      </section></Show>}</For>
  </>;
}

/** チャットや担当の状態が変わった時と、動いているものがある間に読み直す。隠れている間は読まない。 */
function createFollowed<T>(props: Props, key: () => string, read: () => Promise<T>) {
  const query = createQuery<T>(key, read);
  let missed = false;
  const again = () => { if (query.busy() || !props.shown) missed = true; else { missed = false; void query.reload(); } };
  createEffect(() => props.shown && !query.busy(), ready => { if (ready && missed) again(); });
  createEffect(() => props.screen.work!.chats().map(row => row.id + row.status + row.members?.map(m => m.state).join()).sort().join(), (mark, before) => {
    if (before !== undefined && mark !== before) again();
  });
  createLiveRefresh(() => props.shown && props.screen.online && props.view.running() > 0, again, 10_000);
  return query;
}

function Reading(props: { busy: boolean; error: string; present: boolean; retry: () => void }) {
  return <>
    <Show when={props.busy && !props.present}><p class={css.none} role="status">読み込み中…</p></Show>
    <Show when={props.error}><Failed reason={props.error} retry={props.retry} /></Show>
  </>;
}

/* ---- タイムライン ---- */
function Timeline(props: Props) {
  const query = createFollowed<Schema['Timeline']>(props, () => String(props.view.span()), () => props.screen.work!.api.timeline({ hours: Math.ceil(props.view.span() / 60) }));
  // 時間の幅を替えて読んでいる間も、見ていた行を残す。
  const [data, setData] = createSignal<Schema['Timeline']>();
  createEffect(() => query.data(), value => { if (value) setData(value); });
  // 何も動いていない間も、右端を今の時刻にしておく。
  const [tick, setTick] = createSignal(0);
  createEffect(() => props.shown, shown => {
    if (!shown) return;
    const timer = setInterval(() => setTick(value => value + 1), 30_000);
    return () => clearInterval(timer);
  });
  const now = createMemo(() => { data(); tick(); return Date.now(); });
  const since = () => now() - props.view.span() * 60_000;
  const rows = createMemo(() => tracks(within(data()?.chats ?? [], since()), now(), props.screen.work!.paused()));
  const range = createMemo(() => windowOf(since(), rows(), now()));
  const steps = () => range().from === since() ? spans.find(([value]) => value === props.view.span())![2] : 4;
  return <>
    <div class={css.over}>
      <div class={css.choice} role="group" aria-label="表示する時間"><For each={spans}>{([value, title]) =>
        <button type="button" aria-pressed={props.view.span() === value ? 'true' : 'false'} onClick={() => props.view.setSpan(value)}>{title}</button>}</For></div>
      <p class={css.key}><i data-s="run" />実行中<i data-s="done" />完了<i data-s="bad" />失敗<i data-s="off" />交代・中断</p>
    </div>
    <Reading busy={query.busy()} error={query.error()} retry={() => void query.reload()} present={!!data()} />
    <Show when={data()}><Show when={rows().length} fallback={<p class={css.none}>なし</p>}>
      <div style={{ '--steps': String(steps()) }}>
        <Ticks window={range()} steps={steps()} />
        <For each={rows()} keyed={row => row.chat.id}>{row => <Row screen={props.screen} view={props.view} row={row()} window={range()} now={now()} />}</For>
      </div>
    </Show></Show>
  </>;
}

function Ticks(props: { window: Window; steps: number }) {
  const at = (index: number) => props.window.from + (props.window.to - props.window.from) * index / props.steps;
  return <div class={css.ticks} aria-hidden="true"><For each={Array.from({ length: props.steps + 1 }, (_, i) => i)}>{index =>
    <span>{index ? clock(at(index)) : new Date(at(0)).toDateString() === new Date(props.window.to).toDateString() ? clock(at(0)) : moment(new Date(at(0)).toISOString()) + ' ' + clock(at(0))}</span>}</For></div>;
}

/** 実行の線。段が2つ以上の時は、同時に動いたものを細い線で重ねる。 */
function Lines(props: { rows: readonly (readonly Part[])[]; window: Window }) {
  const share = (ms: number) => ms / Math.max(1, props.window.to - props.window.from) * 100 + '%';
  const deep = () => props.rows.length > 1;
  return <span class={css.track} aria-hidden="true" style={deep() ? { height: props.rows.length * 8 + 4 + 'px' } : {}}>
    <For each={props.rows}>{(parts, row) => <For each={parts.filter(part => part.end >= props.window.from)}>{part =>
      <i data-s={part.tone} title={part.tip} style={{ left: share(Math.max(0, part.start - props.window.from)), width: share(part.end - Math.max(part.start, props.window.from)),
        ...(deep() && { top: row() * 8 + 3 + 'px', height: '6px' }) }} />}</For>}</For>
  </span>;
}

/** チャット1つにつき1行。担当の線は同じ行に重ね、押した時に1人ずつ分けて出す。 */
function Row(props: { screen: ScreenProps; view: View; row: Track; window: Window; now: number }) {
  const [open, setOpen] = createSignal(false);
  const status = () => props.row.running ? 'running' : props.row.chat.status;
  return <div class={css.row}>
    <div class={css.head}>
      <StateMark state={markOf({ ...props.row.chat, status: status() }, props.screen.work!.paused())} />
      <Title screen={props.screen} view={props.view} id={props.row.chat.id} title={props.row.chat.title} status={word({ ...props.row.chat, status: status() })} />
      <Show when={props.row.lanes.length > 1}>
        <button type="button" class={css.more} aria-expanded={open() ? 'true' : 'false'} aria-label={'担当' + props.row.lanes.length + '人'} onClick={() => setOpen(!open())}>
          {props.row.lanes.length}人<Icon name="chevron" /></button></Show>
      <time>{props.row.time}</time>
    </div>
    <Show when={open() && props.row.lanes.length > 1} fallback={<Lines rows={props.row.rows} window={props.window} />}>
      <For each={props.row.lanes} keyed={lane => lane.member_id ?? ''}>{lane => <Member lane={lane()} window={props.window} now={props.now} />}</For>
    </Show>
  </div>;
}

function Member(props: { lane: Lane; window: Window; now: number }) {
  const name = () => displayName(props.lane.label || '担当');
  return <div class={css.member}>
    <div class={css.head}>
      <span class={css.logo}><MemberLogo handle={name()} logo={props.lane.logo} /></span>
      <span class={css.name}>{name()}</span><time>{laneTime(props.lane, props.now)}</time>
    </div>
    <Lines rows={[partsOf(props.lane, props.now)]} window={props.window} />
  </div>;
}

/* ---- ログ ---- */
const PAGE = 200, MOST = 2000, FOLDED = 6;

function Log(props: Props) {
  const [limit, setLimit] = createSignal(PAGE);
  const chat = () => props.view.chat();
  const query = createFollowed<Schema['WorkLog']>(props, () => chat() + ' ' + limit(), () => props.screen.work!.api.log({ limit: limit(), ...(chat() && { chat_id: chat() }) }));
  // 読み足す間も、読んでいた所を残す。
  const [kept, setKept] = createSignal<{ chat: string; groups: Schema['LogGroup'][] }>({ chat: '', groups: [] });
  createEffect(() => query.data(), data => { if (data) setKept({ chat: chat(), groups: data.groups ?? [] }); });
  const choices = createMemo(() => {
    const rows = props.view.chats(), own = chat();
    return own && !rows.some(row => row.id === own) ? [...rows, { id: own, title: kept().groups[0]?.title || '選んだチャット' }] : rows;
  });
  const list = () => query.data()?.groups ?? (kept().chat === chat() ? kept().groups : []);
  return <>
    <div class={css.over}><select aria-label="チャット" value={chat()} onChange={event => { setLimit(PAGE); props.view.setChat(event.currentTarget.value); }}>
      <option value="">すべてのチャット</option>
      <For each={choices()} keyed={row => row.id}>{row => <option value={row().id} selected={chat() === row().id}>{brief(row().title)}</option>}</For>
    </select></div>
    <Reading busy={query.busy()} error={query.error()} retry={() => void query.reload()} present={!!list().length || !!query.data()} />
    <For each={list()} keyed={group => group.id} fallback={<Show when={query.data()}><p class={css.none}>なし</p></Show>}>{group => <Group screen={props.screen} view={props.view} group={group()} />}</For>
    <Show when={query.data()?.more && limit() < MOST}><button type="button" class={css.older} onClick={() => setLimit(count => Math.min(MOST, count + PAGE))}>以前の記録</button></Show>
  </>;
}

/** 同じチャットと担当の続いた行は、名前を1回だけ出してまとめる。 */
function Group(props: { screen: ScreenProps; view: View; group: Schema['LogGroup'] }) {
  const [all, setAll] = createSignal(false);
  const lines = () => props.group.lines ?? [];
  const shown = () => all() || lines().length <= FOLDED + 1 ? lines() : lines().slice(0, FOLDED);
  const at = () => lines().find(line => line.at)?.at;
  const by = () => props.group.label && displayName(props.group.label);
  return <section class={css.row} aria-label={props.group.title}>
    <div class={css.head}>
      <Title screen={props.screen} view={props.view} id={props.group.chat_id} title={props.group.title} />
      <small title={by()}>{by()}</small>
      <time>{at() && !isToday(at()) ? moment(at()) : ''}</time>
    </div>
    <ol class={css.lines}><For each={shown()}>{line => <li data-s={line.kind === 'tool' ? line.ok ? undefined : 'bad' : line.kind === 'end' && line.state === 'failed' ? 'bad' : 'mark'}>
      <time title={line.at ? undefined : '時刻の記録なし'}>{line.at ? clock(line.at) : '—'}</time>
      <Show when={line.kind === 'tool'} fallback={<span>{line.kind === 'start' ? '開始' : ending(line)}{line.what && `　${line.what}`}</span>}>
        <span title={line.what}><b>{line.tool}{line.ok ? '' : '（失敗）'}</b> {line.what}</span>
      </Show>
    </li>}</For></ol>
    <Show when={shown().length < lines().length}><button type="button" class={css.older} onClick={() => setAll(true)}>ほか{lines().length - shown().length}行</button></Show>
  </section>;
}
