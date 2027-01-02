import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';

import { api, autonomous, json, message, type ScreenProps } from '../../platform';
import { loadDay, planDay } from '../../shell/Today';
import { actions, createCommandList, labels, type Action } from '../chat/Commands';
import { createMentions } from '../chat/Mentions';
import { createCompletion } from '../../shell/Snippets';
import { modelLabel } from '../modelAvailability';
import { statusLabel } from '../tasks/model';
import { action, createQuery } from './async';
import { dayOf, dayTitle, segment, waitingSince, type ResidentMessage, type Schema } from './domain';
import css from './dots.module.css';
import type { TabProps } from './dots';
import { Confirm, Prose } from './parts';
import { createResident, type Desk } from './resident';
import { Icon } from '../../Icon';
import { followCentre } from '../work/centre';
import { Beside, Entrance } from '../work/overview/Beside';
import type { View } from '../work/overview/view';
import { Question, Speech } from '../work/Messages';
import { Status } from '../work/Status';
import { RefChip } from '../work/RefChip';
import { sendKey } from '../work/Composer';
import composer from '../work/Composer.module.css';
import { Reactions } from '../chat/Reactions';
import { DraftFiles, SentFiles } from '../chat/Files';
import { MAX_WORDS, pasted } from './DeskFiles';
import { ActionState, ReadState } from './shared';
import { WorkRuleCard } from '../workRules/WorkRuleCard';
import { isWorkRuleProposal } from '../workRules/types';

type Card = NonNullable<ResidentMessage['cards']>[number];
type TalkProps = { screen: ScreenProps; desk: Desk };

function ChatLink(props: { screen: ScreenProps; card: Card }) {
  const live = createMemo(() => props.screen.work?.chats().find(row => row.id === props.card.id || row.card_id === props.card.id));
  return <button type="button" class={css.card} title={props.card.title}
    onClick={() => props.screen.navigate('work', live()?.id ?? props.card.id)}>
    <Icon name="conversations" />
    <strong>{live()?.title || props.card.title || '仕事のチャット'}</strong>
    <Show when={live()}>{chat => <>
      <Status row={chat()} />
      <small>{chat().line}</small>
    </>}</Show>
  </button>;
}

function LinkCard(props: { screen: ScreenProps; card: Schema['AoidotsCardOut'] }) {
  const task = () => props.card.type === 'task';
  const note = () => task() ? ['タスク', props.card.status && statusLabel(props.card.status)].filter(Boolean).join(' · ') : 'Docs';
  return <button type="button" class={css.card} title={props.card.title}
    onClick={() => task() ? props.screen.navigate('tasks', props.card.id, props.card.project_id ?? undefined) : props.screen.navigate('docs', props.card.id)}>
    <svg class={css.ic} viewBox="0 0 18 18" fill="none" stroke="var(--muted-foreground)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <Show when={task()} fallback={<path d="M5 2.5h5.5L14 6v9.5H5zM10.5 2.5V6H14M7.5 9.5h4M7.5 12.5h4" />}>
        <rect x="3" y="3" width="12" height="12" rx="3" /><path d="M6 9l2 2 4-4" />
      </Show>
    </svg>
    <strong>{props.card.title || (task() ? 'タスク' : 'Docs')}</strong>
    <small>{note()}</small>
  </button>;
}

function Cards(props: TalkProps & { cards: Card[] }) {
  return <div class={css.cards}>
    <For each={props.cards} keyed={card => card.type + ':' + card.id}>{card => {
      const other = () => { const value = card(); return value.type === 'chat' ? undefined : value; };
      const proposal = () => {
        const value = other();
        return value?.type === 'work_rule' && isWorkRuleProposal(value.work_rule) ? value.work_rule : undefined;
      };
      return <Show when={other()} fallback={<ChatLink screen={props.screen} card={card()} />}>{item =>
        <Show when={proposal()} fallback={<LinkCard screen={props.screen} card={item()} />}>{rule =>
          <WorkRuleCard proposal={rule()} onUpdated={props.desk.updateWorkRule} />}
        </Show>}
      </Show>;
    }}</For>
  </div>;
}

function Utterance(props: TalkProps & { entry: ResidentMessage; continued: boolean }) {
  const cards = () => props.entry.cards ?? [];
  const owner = () => props.entry.role === 'user';
  const name = () => owner() ? '本人' : props.entry.kind === 'dola_basic_chat' ? 'Dola' : 'AoiDots';
  return <Reactions session={props.desk.threadId()} post={props.entry.id} actor={props.screen.user?.id ?? ''}
    value={props.entry.metadata?.reactions} update={props.desk.reactions} error={props.desk.outgoing.setError}
    name={name()} own={owner()}>
    <Speech handle={name()}
      logo={owner() ? '' : 'routing-profile'} model={props.entry.model ?? null}
      continued={props.continued} at={props.entry.created_at ?? ''}>
      <Show when={props.entry.content && !(props.entry.kind === 'task_dispatch' && cards().length)}>
        <Prose text={props.entry.content} fold />
      </Show>
      <SentFiles items={props.entry.attachments?.map(({ name, path, size, mime_type }) =>
        ({ name, path, ...(size ? { size } : {}), ...(mime_type ? { mime_type } : {}) }))} session={props.desk.threadId()} message={props.entry.id} />
      <For each={props.entry.refs}>{target => <RefChip target={target} />}</For>
      <Show when={cards().length}><Cards screen={props.screen} desk={props.desk} cards={cards()} /></Show>
    </Speech>
  </Reactions>;
}

/** 日付が変わる所にだけ見出しを付ける。発言は1件ずつ、そのまま並べる。 */
export function dated(messages: ResidentMessage[]) {
  let day = '';
  return messages.map((entry, index) => {
    const today = dayOf(entry.created_at);
    const heading = today && today !== day ? dayTitle(entry.created_at) : '';
    if (today) day = today;
    const previous = messages[index - 1];
    const continued = !heading && previous?.role === entry.role && previous.model === entry.model && previous.kind === entry.kind;
    return { entry, heading, continued };
  });
}

interface Chosen { id: string; title: string }
function Composer(props: TalkProps & { sent: () => void }) {
  let input!: HTMLTextAreaElement;
  let chooser!: HTMLInputElement;
  const [drag, setDrag] = createSignal(false);
  const [menu, setMenu] = createSignal(false);
  const [fresh, setFresh] = createSignal(false);
  const { task, setTask, selectedCommand, setSelectedCommand, projectContext, setProjectContext,
    research, setResearch } = untrack(() => props.desk.input);
  const [composing, setComposing] = createSignal(false);
  const plan = createQuery<Awaited<ReturnType<typeof loadDay>>>(() => menu() && props.screen.work && props.screen.online ? '/api/tasks?projection=today' : undefined, (_url, signal) => loadDay(signal));
  const tasks = createMemo(() => plan.data() ? planDay(plan.data()!, new Date()).entries.slice(0, 8) : []);
  const busy = () => props.desk.outgoing.busy();
  const [picking, setPicking] = createSignal(false);
  const choice = action();
  const models = createQuery<Schema['AoidotsDeskModelsOut']>(() => props.desk.threadId() && props.screen.online ?
    '/api/aoidots/desk-model?session_id=' + segment(props.desk.threadId()) : undefined);
  const chosen = () => models.data()?.selected ?? null;
  const chosenName = () => {
    const row = models.data()?.models.find(item => item.id === chosen());
    return row ? modelLabel(row.label, row.disabled_by) : chosen() ? '指定中' : '自動';
  };
  let picker!: HTMLDivElement;
  let more!: HTMLButtonElement;
  function choose(model: string | null) {
    const session = props.desk.threadId();
    function selected(value: Schema['AoidotsDeskModelsOut']) {
      if (session !== props.desk.threadId()) return;
      models.replace(value);
      setPicking(false);
      focus();
    }
    void choice.run(() => api<Schema['AoidotsDeskModelsOut']>('/api/aoidots/desk-model', json('PUT', { session_id: session, model })), selected);
  }
  function togglePicker() {
    const open = !picking();
    setPicking(open);
    setMenu(false);
    if (!open) return;
    choice.clear();
    void models.reload();
    onSettled(() => (picker?.querySelector<HTMLButtonElement>('button:enabled[aria-pressed="true"]') ?? picker?.querySelector('button'))?.focus());
  }
  function toggleMore() {
    const open = !menu();
    setMenu(open);
    setFresh(false);
    setPicking(false);
    if (open) onSettled(() => picker?.querySelector<HTMLButtonElement>('button:enabled')?.focus());
  }
  function closePicker() {
    if (menu()) { setMenu(false); more.focus(); }
    else { setPicking(false); more.parentElement?.querySelector<HTMLButtonElement>('[data-desk-model]')?.focus(); }
  }
  // 外を押したら閉じる。Esc は一覧の外にフォーカスがあっても効く。
  createEffect(() => picking() || menu(), open => {
    if (!open) return;
    const outside = (event: Event) => {
      const target = event.target as Element;
      if (!picker?.contains(target) && !target.closest?.('[data-desk-model]') && !more.contains(target)) {
        setPicking(false);
        setMenu(false);
      }
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return;
      event.preventDefault();
      closePicker();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  });
  function pickerKeys(event: KeyboardEvent) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const rows = [...picker.querySelectorAll<HTMLButtonElement>('button:enabled')];
    const at = rows.indexOf(document.activeElement as HTMLButtonElement);
    rows[(at + (event.key === 'ArrowDown' ? 1 : rows.length - 1)) % rows.length]?.focus();
  }
  const text = () => props.desk.draft();
  const commands = createCommandList(() => (busy() || composing()) ? '' : text(), () => undefined, name => {
    if (busy()) return;
    if (name === 'project') {
      props.desk.setDraft('');
      setProjectContext(value => !value);
      focus();
      return;
    }
    if (name === 'research') {
      props.desk.setDraft('');
      setResearch(value => !value);
      focus();
      return;
    }
    if (Object.hasOwn(actions, name)) {
      props.desk.setDraft('');
      setSelectedCommand(name as Action);
      focus();
      return;
    }
    props.desk.setDraft('/' + name + ' ');
    setSelectedCommand(undefined);
    focus();
  }, { field:()=>input, extra: [['lean', 'Lean 4 形式仕様の策定・検証']], idPrefix: 'desk-command-' });
  const mentions = createMentions({
    project: () => undefined,
    session: () => props.desk.threadId(),
    actor: () => props.screen.user?.id ?? '',
    field: () => input,
    idPrefix: 'desk-mention-',closeCompletion:()=>completion.close(),
    select: (value) => {
      props.desk.setDraft(value);
    },
  });
  // 通常Chatと同じ定型文の補完。候補がある時だけTabとEnterで確定し、無い時は標準のキー操作に任せる。
  const completion = createCompletion(true);
  createEffect(() => props.desk.messages().length, (count, prev) => {
    if (prev !== undefined && count > prev && !untrack(text)) {
      setSelectedCommand(undefined);
      setProjectContext(false);
      setResearch(false);
    }
  });
  createEffect(() => props.desk.threadId(), (id, previous) => {
    if (previous && id !== previous) {
      setTask(undefined);
      setSelectedCommand(undefined);
      setProjectContext(false);
      setResearch(false);
      mentions.close();
      focus();
    }
  });
  const sendable = () => !busy() && props.screen.online && (selectedCommand() === 'help' || !!task() || !!text().trim() || props.desk.files().length > 0) && !!props.desk.threadId();
  function focus() {
    onSettled(() => { input.focus({ preventScroll: true }); input.setSelectionRange(input.value.length, input.value.length); });
  }
  function composeOutgoing() {
    const trimmed = text().trim();
    const prefixes: string[] = [];
    const cmd = selectedCommand();
    if (cmd && !new RegExp('^/' + cmd + '(?:\\s|$)', 'i').test(trimmed)) prefixes.push('/' + cmd);
    if (projectContext() && !/^\/project(?:\s|$)/i.test(trimmed)) prefixes.push('/project');
    if (research() && !/^\/research(?:\s|$)/i.test(trimmed)) prefixes.push('/research');
    if (!prefixes.length) return trimmed;
    return [prefixes.join(' '), trimmed].filter(Boolean).join(' ').trim();
  }
  function pick(row: ReturnType<typeof tasks>[number]) {
    setTask({ id: row.task.id, title: row.title });
    setMenu(false);
    focus();
  }
  function addTask(target: Chosen) {
    const { desk, screen } = props;
    const work = screen.work;
    if (!work) return;
    const files = desk.files();
    const instruction = text().trim();
    void desk.outgoing.run(async () => work.start({ task_id: target.id, text: instruction,
      ...(files.length ? { attachments: await desk.store(files) } : {}) }), chat => {
      setTask(undefined);
      desk.setDraft('');
      desk.setFiles([]);
      onSettled(() => screen.navigate('work', chat.id));
    }, message);
  }
  function send(basic = false) {
    if (!sendable()) return;
    const target = task();
    if (target && !basic) { addTask(target); return; }
    setMenu(false);
    mentions.close();
    completion.close();
    props.sent();
    const composed = composeOutgoing();
    if (composed === text()) props.desk.send(basic ? 'dola-basic-chat' : 'desk');
    else props.desk.send(basic ? 'dola-basic-chat' : 'desk', composed, true);
  }
  return <div class={css.dock}
    onDragOver={e => { if (!busy() && e.dataTransfer?.types.includes('Files')) { e.preventDefault(); setDrag(true); } }}
    onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrag(false); }}
    onDrop={e => { setDrag(false); if (!busy() && e.dataTransfer?.files.length) { e.preventDefault(); props.desk.attach([...e.dataTransfer.files]); } }}><div class={css.col}>
    <input ref={chooser} type="file" multiple hidden aria-label="添付するファイル" onChange={e => {
      props.desk.attach([...(e.currentTarget.files ?? [])]); e.currentTarget.value = ''; focus(); }} />
    <ActionState state={props.desk.outgoing} />
    <ActionState state={choice} />
    <Show when={picking()}>
      <div class={css.plus} ref={picker} role="group" aria-label="会話のモデル" onKeyDown={pickerKeys}>
        <h3>この会話で使うモデル</h3>
        <button type="button" aria-pressed={chosen() ? 'false' : 'true'} disabled={choice.busy()} onClick={() => choose(null)}>自動</button>
        <ReadState busy={models.busy() && !models.data()} error={models.error()} retry={() => void models.reload()} present={!!models.data()} />
        <For each={models.data()?.models.filter(row => !row.disabled_by || row.id === chosen()) ?? []} keyed={row => row.id}>{(row, index) =>
          <button type="button" aria-pressed={chosen() === row().id ? 'true' : 'false'} disabled={choice.busy() || !!row().disabled_by} onClick={() => choose(row().id)}>
            {modelLabel(row().label, row().disabled_by)}<Show when={!row().disabled_by}><small class={css.rank}>{index() + 1}位</small></Show></button>}
        </For>
      </div>
    </Show>
    <Show when={menu()}>
      <div ref={picker} class={css.plus} role="group" aria-label="添付・仕事・その他" onKeyDown={pickerKeys}>
        <button type="button" disabled={busy()} onClick={() => { setMenu(false); chooser.click(); }}>ファイルを添付</button>
        <hr />
        <Show when={props.screen.work && props.screen.online}>
          <h3>仕事を頼むタスク</h3>
          <ReadState busy={plan.busy()} error={plan.error()} retry={() => void plan.reload()} present={!!plan.data()} />
          <For each={tasks()} fallback={<Show when={plan.data()}><p class={css.dimt} style={{ padding: '4px 8px' }}>今日のタスクはありません</p></Show>}>{row =>
            <button type="button" disabled={busy()} onClick={() => pick(row)}>{row.title}<small>{row.reason}</small></button>}
          </For>
          <button type="button" onClick={() => props.screen.navigate('tasks')}>ほかのタスクを選ぶ</button>
          <hr />
        </Show>
        <Show when={props.desk.dolaBasic()}>
          <button type="button" disabled={!sendable() || !text().trim() || text().length > 2000 || props.desk.files().length > 0} onClick={() => send(true)}>Dolaに質問</button>
        </Show>
        <Show when={fresh()} fallback={<button type="button" disabled={!props.screen.online || busy()} onClick={() => { setFresh(true); onSettled(() => picker?.querySelector<HTMLButtonElement>('[aria-label="確認"] button')?.focus()); }}>新しい会話</button>}>
          <Confirm safe text="今の会話を閉じて、新しい会話を始めますか？" yes="始める" cancel={() => setFresh(false)}
            run={() => { setFresh(false); setMenu(false); props.desk.newThread(); }} />
        </Show>
      </div>
    </Show>
    <Show when={task()}>{row => <div class={css.opts} style={{ 'margin-bottom': '6px' }}>
      <span class={css.dimt}>仕事を頼む：{row().title}</span>
      <button type="button" class={css.ghost} disabled={busy()} onClick={() => setTask(undefined)}>タスクを外す</button>
    </div>}</Show>
    <div class={css.suggestWrap}>
      {commands.list()}
      {mentions.list()}
    </div>
    <Show when={selectedCommand() || projectContext() || research()}>
      <div class={css.cmdFlags} role="group" aria-label="選択中のコマンド">
        <Show when={selectedCommand()}>{cmd =>
          <button type="button" disabled={busy()} title={labels[cmd()]} onClick={() => setSelectedCommand(undefined)}>/{cmd()} ×</button>
        }</Show>
        <Show when={projectContext()}>
          <button type="button" disabled={busy()} onClick={() => setProjectContext(false)}>プロジェクト文脈 ×</button>
        </Show>
        <Show when={research()}>
          <button type="button" disabled={busy()} onClick={() => setResearch(false)}>詳しく調べる ×</button>
        </Show>
      </div>
    </Show>
    <Show when={props.desk.uploadPercent() !== undefined}><small role="status">送信中… {props.desk.uploadPercent()}%</small></Show>
    <DraftFiles files={props.desk.files()} disabled={busy()} remove={file => props.desk.setFiles(list => list.filter(item => item !== file))} />
    <form class={composer.box} data-drag={drag() ? 'yes' : undefined} onSubmit={e => { e.preventDefault(); send(); }}>
      <textarea ref={input} name="resident_message" rows={1} maxlength={MAX_WORDS} placeholder={task() ? '追加の指示' : 'AoiDotsに相談・依頼'} aria-label="AoiDotsへのメッセージ"
        readonly={busy()} value={text()} onInput={e => {
          const val = e.currentTarget.value;
          props.desk.setDraft(val);
          commands.change();
          if (!composing()) {
            completion.input(e.currentTarget);
            mentions.input(e.currentTarget);
          }
        }}
        aria-autocomplete="list" aria-controls={mentions.trigger()?mentions.menuId:undefined} aria-activedescendant={mentions.active()}
        onBlur={()=>{completion.close();mentions.close();}}
        onClick={()=>{completion.close();mentions.input(input);}}
        onPaste={e => {
          const text = e.clipboardData?.getData('text/plain').replaceAll('\r\n', '\n') ?? '';
          const long = text && pasted(e.currentTarget, text, props.desk.files());
          const list = long ? [long] : text ? [] : [...(e.clipboardData?.files ?? [])];
          if (list.length) { e.preventDefault(); props.desk.attach(list); }
        }}
        onCompositionStart={() => { setComposing(true); completion.close(); }}
        onCompositionEnd={e => { setComposing(false); completion.input(e.currentTarget); mentions.input(e.currentTarget); }}
        onKeyDown={e => {
          if (e.defaultPrevented || e.isComposing || composing() || e.keyCode === 229) return;
          completion.key(e);
          if (e.defaultPrevented) return;
          mentions.key(e);
          if (!e.defaultPrevented) commands.key(e, input);
          if (e.defaultPrevented) return;
          if (sendKey(e, composing())) {
            e.preventDefault();
            send();
          }
        }} />
      {completion.list()}
      <div class={composer.tools}>
        <button ref={more} type="button" class={css.sq} aria-label="添付・仕事・その他" title="添付・仕事・その他" aria-expanded={menu() ? 'true' : 'false'}
          onClick={toggleMore}>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
        </button>
        <button type="button" class={css.deskModel} data-desk-model="" aria-label={'会話のモデル：' + chosenName()} title="この会話で使うモデル"
          aria-expanded={picking() ? 'true' : 'false'} disabled={!props.desk.threadId() || !props.screen.online} onClick={togglePicker}><span>{chosenName()}</span></button>
        <button type="submit" class={[css.sq, css.send]} aria-label={busy() ? '送信中' : task() ? '仕事を頼む' : '送信'} title={task() ? '仕事を頼む' : '送信'} disabled={!sendable()}>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6" /></svg>
        </button>
      </div>
    </form>
  </div></div>;
}

/** いましていることと、頼んでからの時間。 */
function Working(props: { desk: Desk }) {
  const [now, setNow] = createSignal(Date.now());
  onSettled(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); });
  const since = createMemo(() => waitingSince(props.desk.messages()));
  const time = () => { const s = since() ? Math.max(0, Math.floor((now() - since()!) / 1000)) : 0; return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  return <p class={css.dimt}><span role="status">{props.desk.doing() || (props.desk.streams().length ? '返事を書いています' : '考えています')}</span> <time>{time()}</time></p>;
}

function Talk(props: TalkProps) {
  let list!: HTMLDivElement;
  let follow = true;
  const [newer, setNewer] = createSignal(false);
  createEffect(() => props.desk.threadId(), () => { follow = true; setNewer(false); });
  function bottom() { list.scrollTop = list.scrollHeight; follow = true; setNewer(false); }
  // 幅が変わって折り返した時と、入れ替えて出していた欄を閉じた時も、最後の発言を見せておく。
  onSettled(() => {
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => { if (follow && list.clientHeight) bottom(); });
    observer.observe(list);
    observer.observe(list.firstElementChild!);
    return () => observer.disconnect();
  });
  const pieces = createMemo(() => dated(props.desk.messages()));
  const questions = createMemo(() => props.screen.work?.asks().filter(ask => ask.place === 'desk') ?? []);
  createEffect(() => [props.desk.messages().at(-1)?.id, props.desk.streams().at(-1)?.[1], questions().length] as const,
    ([id, delta, asked], previous) => {
      if (follow) onSettled(bottom);
      else if (previous && (previous[0] !== id || previous[1] !== delta || previous[2] < asked)) setNewer(true);
    });
  return <>
    <div class={css.scroll} ref={list} role="log" aria-label="AoiDotsとの会話" onScroll={e => {
      const box = e.currentTarget;
      follow = box.scrollHeight - box.scrollTop - box.clientHeight < 56;
      if (follow) setNewer(false);
    }}>
      <div class={[css.col, css.talk]}>
        <ReadState busy={props.desk.loading()} error={props.desk.loadError()} retry={() => props.desk.resync()} present={!!props.desk.messages().length} />
        <For each={pieces()} keyed={piece => piece.entry.id}>{piece => <>
          <Show when={piece().heading}><p class={css.day}>{piece().heading}</p></Show>
          <Utterance screen={props.screen} desk={props.desk} entry={piece().entry} continued={piece().continued} />
        </>}</For>
        <For each={props.desk.streams()} keyed={item => item[0]}>{stream => <Speech handle="AoiDots" logo="routing-profile" at=""><Prose text={stream()[1]} /></Speech>}</For>
        <Show when={props.desk.streams().length > 0 || props.desk.incomplete()}>
          <div class={css.working}>
            <Working desk={props.desk} />
            <button type="button" class={css.btn} disabled={props.desk.stopping.busy() || !props.screen.online} onClick={() => props.desk.stop()}>停止</button>
          </div>
        </Show>
        <ActionState state={props.desk.stopping} />
        <For each={questions()} keyed={ask => ask.id}>{ask => <Question online={props.screen.online} ask={ask()} work={props.screen.work!} onAnswer={props.desk.resync} />}</For>
      </div>
    </div>
    <Show when={newer()}><div class={css.col}><button type="button" class={css.btn} onClick={bottom}>新着へ ↓</button></div></Show>
    <Composer screen={props.screen} desk={props.desk} sent={() => { follow = true; }} />
  </>;
}

function Conversation(props: TalkProps & { openList?: (() => void) | undefined; view: View }) {
  let pane!: HTMLElement;
  onSettled(() => props.screen.dotsDrawer ? undefined : followCentre(pane));
  return <section ref={pane} class={[css.app, css.resident]}>
    <Show when={props.screen.route.section === 'desk'}>
      <header class={css.head}>
        <Show when={props.screen.leaveDots}>{leave =>
          <button type="button" class={css.sq} aria-label="元の画面に戻る" title="元の画面に戻る（Alt＋Shift＋D）" onClick={() => leave()()}><Icon name="back" /></button>}
        </Show>
        <Show when={props.openList}>{open =>
          <button type="button" class={css.sq} aria-label="一覧を開く" onClick={() => open()()}><Icon name={props.screen.leaveDots ? "panel" : "back"} /></button>}
        </Show>
        <h1>AoiDots</h1>
        <Show when={!props.desk.connected() && !props.desk.blocked() && !props.desk.loading()}>
          <small role="status" class={css.dimt}>{props.screen.online ? '再接続中…' : 'オフライン'}</small>
        </Show>
        <Show when={props.screen.work}><Entrance view={props.view} /></Show>
      </header>
    </Show>
    <Show when={!props.desk.blocked()} fallback={<div class={css.col}>
      <ReadState busy={props.desk.loading()} error={props.desk.loadError()} retry={() => props.desk.resync()} /></div>}>
      <Talk screen={props.screen} desk={props.desk} />
    </Show>
  </section>;
}

export function ResidentScreen(props: ScreenProps & { openList?: (() => void) | undefined; view: View }) {
  function Connected() {
    const desk = createResident(props);
    return <Conversation screen={props} desk={desk} openList={props.openList} view={props.view} />;
  }
  return <Show when={autonomous(props.capabilities)}><Connected /></Show>;
}

export default function DeskTab(props: TabProps) {
  return <Beside screen={props.screen}>{view => <Conversation screen={props.screen} desk={props.dots.desk!} view={view} />}</Beside>;
}
