import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';

import { Icon } from '../../Icon';
import { isPeopleChat, displayTime, type Attachment, type ChatMessage, type Conversation } from './conversation';
import type { Generation, SceneImageNotice, SceneImageNotices } from './live';
import { Reactions } from './Reactions';
import { author, groupedAuthor, PersonAvatar, PersonName, resolvePerson, type Person } from './person';
import type { ReactionUpdate } from './reactionUpdates';
import { SentFiles } from './Files';
import { AnswerSteps } from './AnswerSteps';
import { Copy, Glyph, hasPendingSceneImage, MessageBody } from './MessageBody';
import { WorkRuleCard } from '../workRules/WorkRuleCard';
import type { WorkRuleProposalPayload } from '../workRules/types';
import style from './chat.module.css';
import { replyUsage, tokenCount } from './usage';

export interface Sent {
  message: string;
  clientId: string;
  id: string | null | undefined;
  attachments: Attachment[] | undefined;
  at?: string;
}

function speaker(row: ChatMessage, conversation: Conversation | undefined, characterName?: string) {
  if (row.sender_display_name) return row.sender_display_name;
  if (row.role === 'user') return 'あなた';
  if (row.role === 'system') return 'システム';
  if (row.role !== 'assistant') return row.role;
  // A reply carries only the character's id; show the conversation character's display name for it.
  const id = row.metadata?.character_name;
  if (id && id !== conversation?.character_name) return id;
  return characterName || id || conversation?.character_name || 'アシスタント';
}

function seconds(ms: number) {
  if (ms < 60_000) return (ms / 1000).toFixed(1) + '秒';
  const total = Math.round(ms / 1000);
  return Math.floor(total / 60) + '分' + (total % 60) + '秒';
}

/** Wait from the user's message to this reply, its token usage and the visible text's speed. */
function speed(row: ChatMessage, prior: ChatMessage | undefined) {
  if (row.role !== 'assistant' || row.metadata?.delivery_kind) return undefined;
  const parts: string[] = [];
  const notes: string[] = [];
  if (prior?.role === 'user' && prior.created_at && row.created_at) {
    const ms = Date.parse(row.created_at) - Date.parse(prior.created_at);
    if (ms > 0 && ms < 3_600_000) {
      parts.push(seconds(ms));
      notes.push('送信から応答まで ' + seconds(ms));
    }
  }
  const usage = replyUsage(row.metadata);
  if (usage.input) {
    parts.push('入力 ' + tokenCount(usage.input));
    notes.push(`入力 ${usage.input.toLocaleString('en-US')}トークン`);
  }
  if (usage.output) {
    parts.push('出力 ' + tokenCount(usage.output)
      + (usage.reasoning && usage.reasoningIncluded ? `（推論 ${tokenCount(usage.reasoning)}）` : ''));
    if (usage.reasoning && !usage.reasoningIncluded) parts.push('推論 ' + tokenCount(usage.reasoning));
    notes.push(`出力 ${usage.output.toLocaleString('en-US')}トークン`
      + (usage.reasoning
        ? usage.reasoningIncluded
          ? `（うち見えない推論 ${usage.reasoning.toLocaleString('en-US')}）`
          : `、見えない推論 ${usage.reasoning.toLocaleString('en-US')}トークンは別`
        : ''));
  }
  if (usage.rate) {
    parts.push(usage.rate.toFixed(1) + ' tok/s');
    notes.push('速度は最初の文字が出てから終わるまでの、表示された文章の速さ');
  }
  return parts.length ? { text: parts.join(' · '), title: notes.join('\n') } : undefined;
}

function InlineEdit(props: {
  text: string;
  hasAttachments: boolean;
  disabled: boolean;
  busy: boolean;
  onInput: (text: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  let input!: HTMLTextAreaElement;
  let composing = false;
  onSettled(() => {
    if (!input) return;
    input.focus({ preventScroll: true });
    const end = input.value.length;
    input.setSelectionRange(end, end);
  });
  const canSubmit = () => !props.disabled && !props.busy && (!!props.text.trim() || props.hasAttachments);
  return <form class={style.inlineEdit} onSubmit={e => {
    e.preventDefault();
    if (canSubmit()) props.onSubmit();
  }}>
    <textarea
      ref={el => { input = el; }}
      class={style.inlineEditInput}
      aria-label="メッセージを編集"
      rows="1"
      maxlength="131072"
      value={props.text}
      readonly={props.busy}
      onInput={e => props.onInput(e.currentTarget.value)}
      onCompositionStart={() => { composing = true; }}
      onCompositionEnd={() => { composing = false; }}
      onKeyDown={e => {
        if (!composing && !e.isComposing && e.keyCode !== 229 && e.key === 'Escape' && !props.busy) {
          e.preventDefault();
          e.stopPropagation();
          props.onCancel();
          return;
        }
        if (e.key !== 'Enter' || e.isComposing || composing || e.keyCode === 229 || e.shiftKey || e.altKey) return;
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat && canSubmit()) props.onSubmit();
      }}
    />
    <div class={style.inlineEditActions}>
      <button type="button" class="outline" disabled={props.busy} onClick={props.onCancel}>キャンセル</button>
      <button type="submit" class="primary" disabled={!canSubmit()}>送信</button>
    </div>
  </form>;
}

export function Timeline(props: {
  people?: readonly Person[]; rows: ChatMessage[];
  session: Conversation | undefined;
  /** ログイン中の利用者。共有会話では自分の発言だけを右側に置く。 */
  actor?: string | undefined;
  changeModel: () => void;
  reactions: (update: ReactionUpdate) => void;
  reactionError: (detail: string) => void;
  remove: (row: ChatMessage) => void;
  target: string | undefined;
  initial: boolean;
  generation: Generation;
  sceneImages?: SceneImageNotices | undefined;
  accepted: Sent | undefined;
  disabled: boolean;
  extraAction: ((row: ChatMessage) => import('@solidjs/web').JSX.Element) | undefined;
  edit: (message: ChatMessage) => void;
  editing?: { id: string; text: string } | undefined;
  editingBusy?: boolean | undefined;
  editInput?: ((text: string) => void) | undefined;
  editSubmit?: ((message: ChatMessage) => void) | undefined;
  editCancel?: (() => void) | undefined;
  fork: (message: ChatMessage) => void;
  regenerate?: (message: ChatMessage) => void;
  regenerationReason?: (message: ChatMessage) => string | undefined;
  branch: (message: ChatMessage, delta: number) => void;
  characterName?: string | undefined;
  characterMode?: boolean | undefined;
  onWorkRuleUpdated?: ((messageId: string, proposal: WorkRuleProposalPayload) => void) | undefined;
}) {
  function sceneNotice(messageId: string | undefined, runId: string | undefined): SceneImageNotice | undefined {
    const notices = props.sceneImages;
    if (!notices) return undefined;
    if (messageId) {
      const byMessage = notices.byMessage.get(messageId);
      if (byMessage) return byMessage;
    }
    return runId ? notices.byRun.get(runId) : undefined;
  }
  const [limit, setLimit] = createSignal(60);
  const [nearEnd, setNearEnd] = createSignal(true);
  const [missing, setMissing] = createSignal(false);
  let viewport!: HTMLDivElement;
  let follow = true;
  let target: string | undefined;
  let jumping = false;
  let restoreFrame:number|undefined;
  function releaseAnchor() {
    if (restoreFrame===undefined) return;
    cancelAnimationFrame(restoreFrame);
    restoreFrame=undefined;
  }
  onSettled(() => {
    const owner=new AbortController();
    const options={capture:true,passive:true,signal:owner.signal};
    for (const event of ['wheel','pointerdown','touchstart']) viewport.addEventListener(event,releaseAnchor,options);
    viewport.addEventListener('keydown',event => {
      if (!event.isComposing && event.keyCode!==229 &&
          ['ArrowUp','ArrowDown','PageUp','PageDown','Home','End',' '].includes(event.key)) releaseAnchor();
    },options);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (follow && !jumping) bottom();
    });
    observer?.observe(viewport.firstElementChild!);
    return () => { observer?.disconnect(); owner.abort(); releaseAnchor(); };
  });
  const visible = createMemo(() => {
    const rows = props.rows;
    return rows.length <= limit() ? rows : rows.slice(-limit());
  }, {
    // Appending history outside the rendered window must not rebuild the
    // visible message list or recompute speaker grouping.
    equals: (left,right) => left === right ||
      (left.length === right.length && left.every((row,index) => row === right[index])),
  });
  const sent = createMemo(() => {
    const item = props.accepted;
    if (!item || props.rows.some(row => row.role === 'user' &&
      (row.id === item.id || row.client_message_id === item.clientId || row.metadata?.client_message_id === item.clientId))) return;
    return item;
  });
  const [streamAt, setStreamAt] = createSignal('');
  let streamKey = '';
  createEffect(() => [props.generation.run, props.generation.messageId, props.generation.content] as const,
    ([run, messageId, content]) => {
      const key = run || messageId;
      if (content && key !== streamKey) {
        streamKey = key;
        setStreamAt(new Date().toISOString());
      }
      if (!content) streamKey = '';
    });
  const pending = createMemo(() => {
    const current = props.generation;
    if (!current.content) return '';
    if (props.rows.some(row => row.role === 'assistant' &&
      (row.id === current.messageId || (current.run && row.metadata?.agent_run_id === current.run)))) return '';
    return current.content;
  });

  /** The answer being made stands in the conversation from its first moment, also before its first word. */
  const working = createMemo(() => {
    const current = props.generation;
    return !!pending() || current.running && !props.rows.some(row => row.role === 'assistant' &&
      (row.id === current.messageId || !!current.run && row.metadata?.agent_run_id === current.run));
  });
  // What the answers seen on this screen did stays with them after they are saved.
  const [worked, setWorked] = createSignal<ReadonlyMap<string, Pick<Generation, 'steps' | 'started'> & { ended: number }>>(new Map());
  createEffect(() => [props.generation.run, props.generation.steps, props.generation.running, props.generation.started] as const,
    ([run, steps, , started]) => {
      if (run && steps.length) setWorked(old => new Map(old).set(run, { steps, started, ended: Date.now() }));
    });

  function atEnd() {
    follow = viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop < 64;
    setNearEnd(follow);
  }

  function bottom() {
    releaseAnchor();
    viewport.scrollTop = viewport.scrollHeight;
    follow = true;
    setNearEnd(true);
  }

  function older() {
    releaseAnchor();
    const height = viewport.scrollHeight;
    const top = viewport.scrollTop;
    follow = false;
    // The trigger can disappear on the last page. Keep native scroll keys on the feed.
    viewport.focus({preventScroll:true});
    setLimit(n => n + 60);
    restoreFrame = requestAnimationFrame(() => {
      restoreFrame=undefined;
      viewport.scrollTop = top + viewport.scrollHeight - height;
      atEnd();
    });
  }

  createEffect(() => ({ id: props.target, initial: props.initial, rows: props.rows }), ({ id, initial, rows }) => {
    if (initial || !id || target === id) return;
    const index = rows.findIndex(m => m.id === id);
    setMissing(index < 0);
    if (index < 0) return;
    releaseAnchor();
    target = id;
    jumping = true;
    setLimit(old => Math.max(old, rows.length - index + 5));
    onSettled(() => {
      const node = document.getElementById(`chat-message-${id}`);
      if (node && viewport.contains(node)) {
        node.scrollIntoView?.({ block: 'center' });
        node.focus({ preventScroll: true });
      }
      jumping = false;
      atEnd();
    });
  });
  createEffect(() => [props.rows, pending(), sent(), working(), props.generation.steps], () => {
    if (follow && !jumping) bottom();
  });

  return <div class={style.timeline}>
    <div class={style.viewport} ref={el => { viewport = el; }} onScroll={atEnd} style={{'overflow-anchor':'none'}}
      tabindex="0" role="region" aria-label="会話本文" aria-busy={props.initial ? 'true' : 'false'}>
      <div class={style.column}>
        <Show when={props.rows.length > limit()}>
          <button class={style.more} onClick={older}>以前のメッセージを表示</button>
        </Show>
        <Show when={missing() && props.target}><p role="status">対象のメッセージは現在の分岐にありません。</p></Show>
        <Show when={props.initial}><p class={style.statusText} role="status">会話を読み込み中…</p></Show>
        <Show when={!props.initial && !props.rows.length && !sent() && !pending() && !props.generation.running}>
          <div class={style.empty}>
            <Icon name="conversations" />
            <h2>{props.session?.title || '新しい会話'}</h2>
          </div>
        </Show>
        <For each={visible()} keyed={row => row.id}>{(row, index) => {
          const user = createMemo(() => row().role === 'user' &&
            (!props.session?.is_group_chat || !row().sender_id || row().sender_id === props.actor));
          const group = () => !!props.session?.is_group_chat;
          const person = createMemo(() => author(props.people ?? [], row(), props.session, props.actor, props.characterName));
          const name = createMemo(() => group() ? person().name : speaker(row(), props.session, props.characterName));
          const timing = createMemo(() => speed(row(), visible()[index() - 1]));
          const grouped = createMemo(() => {
            const prior = visible()[index() - 1];
            if (group()) return groupedAuthor(prior, row(), prior && author(props.people ?? [], prior, props.session, props.actor, props.characterName).id, person().id);
            return prior && prior.role === row().role && prior.sender_id === row().sender_id &&
              name() === speaker(prior, props.session, props.characterName)
              && (!prior.created_at || !row().created_at || Date.parse(row().created_at!) - Date.parse(prior.created_at) < 300_000);
          });
          const imageNotice = createMemo(() =>
            row().role === 'assistant'
              ? sceneNotice(row().id, typeof row().metadata?.agent_run_id === 'string' ? row().metadata?.agent_run_id : undefined)
              : undefined);
          const isEditing = createMemo(() => user() && props.editing?.id === row().id);
          return <Reactions id={`chat-message-${row().id}`} name={name()}
            people={props.people} session={row().session_id} post={row().id} actor={props.actor ?? ''} value={row().metadata?.reactions}
            update={props.reactions} error={props.reactionError}
            remove={row().can_delete === true ? () => props.remove(row()) : undefined}
            class={[style.entryBody, user() && style.user, grouped() && style.grouped, props.target === row().id && style.target]}
            tools={<div class={style.tools}>
              <Show when={(row().branch_count ?? 0) > 1}>
                <button title="前の分岐" aria-label="前の分岐" class="icon" disabled={props.disabled || !row().branch_index}
                  onClick={() => props.branch(row(), -1)}><Glyph icon="previous" /></button>
                <span>{(row().branch_index ?? 0) + 1} / {row().branch_count}</span>
                <button title="次の分岐" aria-label="次の分岐" class="icon"
                  disabled={props.disabled || (row().branch_index ?? 0) + 1 >= (row().branch_count ?? 1)}
                  onClick={() => props.branch(row(), 1)}><Glyph icon="next" /></button>
              </Show>
              <Copy text={row().content} label="メッセージをコピー" />
              <Show when={user()}>
                <button title="編集して別の分岐に送信" aria-label="編集して別の分岐に送信" class="icon"
                  aria-pressed={isEditing() ? 'true' : undefined}
                  disabled={props.disabled || isEditing()}
                  onClick={() => props.edit(row())}><Icon name="edit" /></button>
              </Show>
              {props.extraAction?.(row())}
              <Show when={row().role==='assistant' && props.regenerate}>
                <button class="icon" title={['再実行',props.regenerationReason?.(row()) ?? '現在のモデルで読み取り専用・元の回答と後続履歴は保持'].filter(Boolean).join('：')}
                  aria-label="再実行" aria-disabled={!!props.regenerationReason?.(row())} disabled={props.disabled}
                  onClick={()=>props.regenerate?.(row())}><Icon name="reload"/></button>
              </Show>
              <button class="icon" title="ここから別の会話を開始" aria-label="ここから別の会話を開始"
                disabled={props.disabled} onClick={() => props.fork(row())}><Glyph icon="fork" /></button>
            </div>}>
            <Show when={!grouped() || displayTime(row().created_at)}>
              <div class={style.byline}>
                <Show when={!grouped()}>
                  <Show when={group()} fallback={<strong>{name()}</strong>}><PersonAvatar person={person()} provider={row().metadata?.route?.provider}/><PersonName person={person()}/></Show>
                  <span>{row().metadata?.model_name || row().metadata?.model || row().metadata?.route?.model}</span>
                </Show>
                <Show when={displayTime(row().created_at)}>{time =>
                  <time datetime={row().created_at} title={displayTime(row().created_at, true)}>{time()}</time>}
                </Show>
                <Show when={timing()}>{value => <span class={style.speed} title={value().title}>{value().text}</span>}</Show>
              </div>
            </Show>
            <div class={[style.bubble, isEditing() && style.editingBubble]}>
              <Show when={row().role === 'assistant' && worked().get(row().metadata?.agent_run_id ?? '')}>{done =>
                <AnswerSteps steps={done().steps} started={done().started} ended={done().ended} running={false} folded />}
              </Show>
              <Show when={row().role !== 'user'} fallback={
                <Show when={isEditing()} fallback={<Show when={row().content}><p class={style.raw}>{row().content}</p></Show>}>
                  <InlineEdit
                    text={props.editing?.text ?? ''}
                    hasAttachments={!!row().metadata?.attachments?.length}
                    disabled={props.disabled || !!props.generation.running}
                    busy={!!props.editingBusy}
                    onInput={text => props.editInput?.(text)}
                    onSubmit={() => props.editSubmit?.(row())}
                    onCancel={() => props.editCancel?.()}
                  />
                </Show>
              }>
                <MessageBody
                  text={row().content}
                  imagePending={imageNotice()?.status === 'pending'}
                  imageError={imageNotice()?.status === 'failed' ? (imageNotice()?.detail || '画像を生成できませんでした') : undefined}
                  onDiagramLoad={() => { if (follow && !jumping) bottom(); }}
                />
              </Show>
              <Show when={row().metadata?.generation_status === 'failed' && row().id === props.rows.at(-1)?.id}>
                <button type="button" class="outline" disabled={props.disabled} onClick={props.changeModel}>別のモデルを選択</button>
              </Show>
              <SentFiles items={row().metadata?.attachments} session={row().session_id} message={row().id}
                loaded={() => { if (follow && !jumping) bottom(); }} />
              <Show when={!props.characterMode && row().role === 'assistant' && row().metadata?.work_rule_proposals?.length}>
                <For each={row().metadata?.work_rule_proposals ?? []} keyed={item => item.proposal_id}>{proposal =>
                  <WorkRuleCard
                    proposal={proposal()}
                    disabled={props.disabled}
                    onUpdated={updated => props.onWorkRuleUpdated?.(row().id, updated)}
                  />}
                </For>
              </Show>
            </div>
          </Reactions>;
        }}</For>
        <Show when={sent()}>{item =>
          <article class={[style.entryBody, style.user]}>
            <div class={style.byline}><Show when={props.session?.is_group_chat} fallback={<strong>あなた</strong>}><PersonAvatar person={resolvePerson(props.people ?? [], props.actor ?? "user", "あなた")}/><PersonName person={resolvePerson(props.people ?? [], props.actor ?? "user", "あなた")}/></Show>
              <Show when={displayTime(item().at)}>{time =>
                <time datetime={item().at} title={displayTime(item().at, true)}>{time()}</time>}
              </Show>
            </div>
            <div class={style.bubble}><Show when={item().message}><p class={style.raw}>{item().message}</p></Show>
              <SentFiles items={item().attachments} session={props.session?.id} message={item().id}
                loaded={() => { if (follow && !jumping) bottom(); }} /></div>
          </article>
        }</Show>
        <Show when={working()}>
          <article class={style.entryBody}>
            <div class={style.byline}><Show when={props.session?.is_group_chat} fallback={<strong>{isPeopleChat(props.session) ? 'アシスタント' :
              props.characterName || props.session?.character_name || 'アシスタント'}</strong>}>
              <PersonAvatar person={resolvePerson(props.people ?? [], props.session?.agent_id || props.session?.character_name || 'assistant', props.characterName || 'アシスタント')}/>
              <PersonName person={resolvePerson(props.people ?? [], props.session?.agent_id || props.session?.character_name || 'assistant', props.characterName || 'アシスタント')}/>
            </Show>
              <Show when={displayTime(streamAt())}>{time =>
                <time datetime={streamAt()} title={displayTime(streamAt(), true)}>{time()}</time>}
              </Show>
            </div>
            <AnswerSteps steps={props.generation.steps} started={props.generation.started} running={props.generation.running}
              phase={props.generation.phase} detail={props.generation.detail} folded={!!pending()} />
            <Show when={pending()}><MessageBody
              text={pending()}
              imagePending={hasPendingSceneImage(pending()) || sceneNotice(props.generation.messageId, props.generation.run)?.status === 'pending'}
              imageError={sceneNotice(props.generation.messageId, props.generation.run)?.status === 'failed'
                ? (sceneNotice(props.generation.messageId, props.generation.run)?.detail || '画像を生成できませんでした')
                : undefined}
              onDiagramLoad={() => { if (follow && !jumping) bottom(); }}
            /></Show>
          </article>
        </Show>
      </div>
    </div>
    <Show when={!nearEnd() && props.rows.length}>
      <button class={['outline', style.bottom]} aria-label="最新のメッセージへ" title="最新のメッセージへ" onClick={bottom}>
        <Glyph icon="down" />
      </button>
    </Show>
  </div>;
}
