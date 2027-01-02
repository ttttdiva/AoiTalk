import { createDragReorder } from '../operations/DragReorder';
import { brief, outcome } from './brief';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import type { Ask, ChatRow } from './api';
import { startsAt } from './Time';
import { boardExtras, groupChats, labels, lanes, reorder } from './boardData';
import { Faces } from './Face';
import { StateMark, Status, summary, watchLimits } from './Status';
import type { Work } from './store';
import { Entrance } from './overview/Beside';
import type { View } from './overview/view';
import { AskMore, AskStep, question, shortAbout } from './AskText';
import s from './Board.module.css';

export function Controls(props: { screen: ScreenProps; running: number }) {
  const work = () => props.screen.work!;
  const paused = () => work().paused();
  watchLimits(props);
  const disabled = () => work().updating() || !props.screen.online || !work().limits()?.can_update;
  return <>
    <Show when={work().limits()} fallback={<span>動作中 {props.running}人</span>}>{value => <>
      <label title="同時に動ける担当の人数"><span>稼働中</span>
        <span aria-label={`動いている担当 ${props.running}人`}>{props.running}人 / 上限</span>
        <select aria-label="同時に動ける担当の人数" disabled={disabled()} value={value().max_concurrent}
          onChange={event => {
            const select = event.currentTarget;
            const max_concurrent = Number(select.value);
            select.value = String(value().max_concurrent);
            void work().updateLimits({max_concurrent});
          }}>
          <For each={Array.from({length:value().max_concurrent_limit}, (_, i) => i + 1)}>{n => <option value={n}>{n}人</option>}</For>
        </select>
      </label>
      <button class="outline" disabled={disabled()} title={paused() ? '担当の作業を再開' : '動いている回が終わったら一時停止'}
        onClick={() => void work().updateLimits({paused: !paused()})}>{paused() ? '再開' : '一時停止'}</button>
    </>}</Show>
    <Show when={work().updating()}><span class={s.update} role="status">更新中…</span></Show>
    <Show when={work().limitsError()}><span role="alert">{work().limitsError()} <button onClick={() => void work().updateLimits()}>再試行</button></span></Show>
  </>;
}

function Question(props: { ask: Ask; work: Work; online: boolean }) {
  const [pending, setPending] = createSignal('');
  const [error, setError] = createSignal('');
  let locked = false;
  async function answer(choice: string, button: HTMLButtonElement) {
    if (locked || !props.online) return;
    locked = true;
    const ask = props.ask;
    const opener = button.closest('article')?.querySelector('button');
    setPending(choice);
    setError('');
    try {
      const result = await props.work.api.answer(ask.id, {version: ask.version, choice, text: ''});
      props.work.apply({type:'chat.ask', ask:result});
      if (document.activeElement === button || document.activeElement === document.body) opener?.focus();
    } catch (reason) {
      setError(message(reason));
      void props.work.reload();
    } finally {
      setPending('');
      locked = false;
    }
  }
  return <div class={s.ask}>
    <span>{question(props.ask).lead}</span>
    <AskStep ask={props.ask} board={true}/>
    <Show when={shortAbout(props.ask)}><div>{shortAbout(props.ask)}</div></Show>
    <AskMore ask={props.ask}/>
    <For each={props.ask.choices} keyed={option => option.id}>{option =>
      <button class="outline" disabled={!props.online || !!pending()} title={option().detail}
        onClick={e => void answer(option().id, e.currentTarget)}>{pending() === option().id ? '送信中…' : option().label}</button>}
    </For>
    <Show when={error()}><span role="alert">{error()}</span></Show>
  </div>;
}

function Summary(props: { row: ChatRow; paused:boolean | undefined; open: () => void; question: string | undefined }) {
  const until = () => !(props.paused ?? props.row.paused) && props.row.waits_until;
  const line = () => brief(props.question) || outcome(summary(props.row,props.paused));
  return <button class={s.open} onClick={() => props.open()} title={brief(props.row.title) + '\n' + line()}>
    <Show when={props.row.asks > 0}><span class={s.reply}><StateMark state="asking"/>回答待ち</span></Show>
    <strong>{brief(props.row.title)}</strong>
    <span class={s.detail}>
      <Faces members={props.row.members??[]}/>
      <Show when={props.row.status!=='cancelled'}><span class={s.line}>{line()}</span></Show>
    </span>
    <Show when={until()}>{at => <time datetime={at()}>{startsAt(at())}</time>}</Show>
    <Show when={props.row.status === 'failed' || props.row.status === 'cancelled'}><Status row={props.row}/></Show>
  </button>;
}

export default function Board(props: ScreenProps & { view: View }) {
  const work = () => props.work!;
  const [project, setProject] = createSignal('');
  const [day, setDay] = createSignal(new Date().toDateString());
  const [extras, setExtras] = createSignal<Awaited<ReturnType<typeof boardExtras>>>();
  const [loadError, setLoadError] = createSignal('');
  const [moveError, setMoveError] = createSignal('');
  const [moving, setMoving] = createSignal('');
  const [column, setColumn] = createSignal(0);
  let grid!: HTMLDivElement, locked = false;
  onSettled(() => {
    const timer = setInterval(() => setDay(new Date().toDateString()), 30000);
    return () => clearInterval(timer);
  });
  createEffect(() => ({api:work().api, rows:work().chats(), more:work().more(), today:day(), online:props.online}), state => {
    if (!state.online) return;
    const controller = new AbortController();
    void boardExtras(state.api, state.rows, state.more, state.today, controller.signal).then(data => {
      if (!controller.signal.aborted) { setExtras(data); setLoadError(''); }
    }, reason => { if (!controller.signal.aborted) setLoadError(message(reason)); });
    return () => controller.abort();
  });
  const rows = createMemo(() => {
    const result = new Map(extras()?.older);
    const today = work().today();
    for (const row of [...today?.running??[],...today?.queued??[]]) result.set(row.id,row);
    for (const row of work().chats()) result.set(row.id, row);
    return [...result.values()];
  });
  const options = createMemo(() => {
    const names = new Map<string,string>();
    for (const row of rows()) if (row.project_id) names.set(row.project_id, row.project_name || row.project_id);
    const seen = new Set<string>(), duplicates = new Set<string>();
    for (const name of names.values()) { if (seen.has(name)) duplicates.add(name); seen.add(name); }
    return [{value:'', label:'すべて', icon:'projects' as const}, ...Array.from(names, ([value,label]) =>
      ({value, label, detail:duplicates.has(label) ? value : undefined}))];
  });
  const groups = createMemo(() => groupChats(rows(), day(), project()));
  const label = (lane:keyof typeof labels) => lane==='queued' && work().paused() ? '一時停止中' : labels[lane];
  const firstLoad = () => work().loading() && !rows().length;
  const running = createMemo(() => rows().reduce((n,row) => n + (row.members?.filter(m => m.state === 'running').length ?? 0), 0));
  const asks = createMemo(() => {
    const map = new Map<string, Ask[]>();
    for (const ask of work().asks()) if (ask.place === 'chat') map.set(ask.chat_id, [...map.get(ask.chat_id) ?? [], ask]);
    return map;
  });
  async function move(id: string, to: number) {
    const queue = groups().queued;
    const from = queue.findIndex(row => row.id === id);
    if (locked || !props.online || from < 0 || from === to || !queue[to]) return;
    locked = true;
    setMoving(id);
    setMoveError('');
    try {
      for (const change of reorder(queue, from, to)) {
        const row = await work().api.patch(change.id, {priority:change.priority});
        work().apply({type:'chat.changed', chat:row});
      }
    } catch (reason) {
      setMoveError(message(reason));
      void work().reload();
    } finally {
      locked = false;
      setMoving('');
    }
  }
  const reorderRows = createDragReorder({ count: () => groups().queued.length, disabled: () => !props.online || !!moving(),
    canMove: (from,to) => !groups().queued[from]?.unavailable && !groups().queued[to]?.unavailable,
    allowStart: (target) => !!target.closest('.' + s.open),
    move: (from,to) => { const item=groups().queued[from]; if(item) void move(item.id,to); } });
  function arrows(event: KeyboardEvent) {
    if (event.isComposing || event.altKey || event.metaKey || event.ctrlKey) return;
    const current = (event.target as HTMLElement).closest('section');
    if (!current) return;
    const columns = Array.from(grid.querySelectorAll('section'));
    const index = columns.indexOf(current);
    const buttons = Array.from(current.querySelectorAll<HTMLButtonElement>('article > button'));
    const row = buttons.indexOf(event.target as HTMLButtonElement);
    const next = event.key === 'ArrowLeft' ? columns[index-1] : event.key === 'ArrowRight' ? columns[index+1] :
      event.key === 'ArrowDown' ? buttons[row+1] : event.key === 'ArrowUp' ? buttons[row-1] : undefined;
    if (next) { event.preventDefault(); next.focus(); }
  }
  return <div class={s.board}>
    <div class={s.tools}>
      <button class={s.back} aria-label="チャット一覧へ戻る" title="チャット一覧へ戻る"
        onClick={() => props.navigate('work')}><Icon name="back"/>一覧</button>
      <Controls screen={props} running={running()}/>
      <ComboBox label="プロジェクト" options={options()} value={project()} change={setProject} class={s.filter}/>
      <span class={s.entrance}><Entrance view={props.view}/></span>
    </div>
    <Show when={!props.online}><p role="status">オフラインのため、最後に取得した内容を表示しています。</p></Show>
    <Show when={firstLoad()}><p role="status">チャットを読み込み中…</p></Show>
    <Show when={work().error() || loadError()}>{error => <p role="alert">{error()} <button disabled={!props.online || work().loading()}
      onClick={() => void work().reload()}>再試行</button></p>}</Show>
    <Show when={moveError()}><p role="alert">{moveError()}</p></Show>
    <div class={s.tabs}>
      <For each={lanes}>{(lane, i) =>
        <button aria-pressed={column() === i() ? 'true' : 'false'} onClick={() => {
          grid.querySelectorAll('section')[i()]?.scrollIntoView({inline:'start', block:'nearest'});
        }}>{label(lane)} <span>{groups()[lane].length}</span></button>}</For>
    </div>
    <div class={s.grid} ref={grid} onKeyDown={arrows} onScroll={() => {
      const width = grid.children[1]!.getBoundingClientRect().left - grid.children[0]!.getBoundingClientRect().left;
      if (width) setColumn(Math.round(grid.scrollLeft / width));
    }}>
      <For each={lanes}>{lane =>
        <section tabindex="0" aria-label={label(lane)} data-lane={lane}>
          <h3>{label(lane)} <span>{groups()[lane].length}</span></h3>
          <For each={groups()[lane]} keyed={row => row.id}
            fallback={<Show when={!firstLoad() && !work().error()}><p>なし</p></Show>}>{(row, i) => {
            const questions = () => asks().get(row().id);
            const single = () => questions()?.length === 1 && !questions()?.[0]?.choices?.length;
            return <article {...reorderRows.row(() => lane === 'queued' ? i() : -1)}>
              <Show when={!row().unavailable} fallback={<p>この会話は開けません</p>}>
              <Summary row={row()} paused={work().paused()} question={single() ? questions()?.[0]?.question : undefined}
                open={() => props.navigate('work', row().id)}/>
              <For each={single() ? [] : questions()} keyed={ask => ask.id}>{ask =>
                <Question ask={ask()} work={work()} online={props.online}/>}</For>
              <Show when={lane === 'queued' && groups().queued.length > 1}>
                <div class={s.order}>
                  <Show when={moving() === row().id}><span role="status">並べ替え中…</span></Show>
                </div>
              </Show>
              </Show>
            </article>;
          }}</For>
        </section>}</For>
    </div>
  </div>;
}
