import { createEffect, createSignal, For, onSettled, Show } from 'solid-js';
import { message } from '../../platform';
import { stableId, submit, type ChatMessage, type Submission } from '../chat/conversation';
import { createFeed, idle } from '../chat/live';
import { MessageBody } from '../chat/MessageBody';
import { createSessionRequests, SessionRequests } from '../operations/SessionRequests';
import { address, type Source } from './locations';
import css from './files.module.css';

export function FileChat(props:{
  selected:string; path:string; name:string; source:Source; online:boolean; dirty:(value:boolean)=>void; close:()=>void;
}) {
  const controller = new AbortController();
  const [rows,setRows] = createSignal<ChatMessage[]>([]);
  const [generation,setGeneration] = createSignal(idle());
  const [text,setText] = createSignal('');
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const [closed,setClosed] = createSignal(false);
  const [failed,setFailed] = createSignal(false);
  let attempt:Submission|undefined;
  let session:Submission['session'];
  let feed:ReturnType<typeof createFeed>|undefined;
  let list!:HTMLDivElement;
  let input!:HTMLTextAreaElement;
  const requests = createSessionRequests(() => session?.id, payload => feed?.send(payload) ?? false);
  const dirty = () => !!text().trim() || busy() || failed();
  const locked = () => !props.online || busy() || generation().running || closed();
  createEffect(dirty, value => { props.dirty(value); });
  createEffect(() => props.online, online => { feed?.setOnline(online); });
  createEffect(() => [rows(),generation().content], () => {
    onSettled(() => { list.scrollTop = list.scrollHeight; });
  });
  onSettled(() => {
    input.focus();
    return () => { controller.abort(); feed?.dispose(); props.dirty(false); };
  });
  function close() {
    if (!busy() && (!dirty() || window.confirm('未送信の質問を破棄しますか？'))) props.close();
  }
  async function send() {
    if (locked() || !text().trim()) return;
    setBusy(true);
    setError('');
    try {
      const file = props.source.kind === 'workspace' || props.source.kind === 'user'
        ? address(props.source,props.path) : undefined;
      attempt ??= {
        clientId:stableId(),createId:stableId(),files:[],saved:[],projectContext:false,profile:'chat',
        ...(session && {session}),
        settings:props.source.kind === 'workspace' ? {project_id:props.source.id} : {},
        ...(!props.selected && file && {mentions:[{type:'file',id:file,name:props.name}]}),
        text:text().trim() + '\n\n[参照ファイル: ' + props.name + ']' + (props.selected ? '\n選択範囲:\n' + props.selected : ''),
      };
      const result = await submit(attempt,controller.signal);
      if (controller.signal.aborted) return;
      session = result.session;
      attempt = undefined;
      setText(''); setFailed(false);
      if (!feed) {
        feed = createFeed(session.id,{
          history:setRows,progress:setGeneration,error:setError,link:state => setClosed(state === 'closed'),
          onTitle:() => {},onRequest:requests.receive,clearRequests:requests.reset,updatesHistory:() => false,
        });
        feed.setOnline(props.online);
      }
      feed.accepted(result.receipt);
    } catch (reason) {
      if (controller.signal.aborted) return;
      setError(message(reason));
      setFailed(!!attempt);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return <aside class={css.fileChat} aria-label="ファイルについて質問">
    <div class={css.dialogTitle}>
      <h2>AIに質問</h2>
      <button disabled={busy()} onClick={close} aria-label="質問欄を閉じる">×</button>
    </div>
    <div ref={list} role="log" class={css.fileMessages}>
      <For each={rows()} keyed={row => row.id}>{row => <article>
        <strong>{row().role === 'user' ? 'あなた' : row().sender_display_name || 'AI'}</strong>
        <MessageBody text={row().content}/>
      </article>}</For>
      <Show when={generation().running}>
        <MessageBody text={generation().content || generation().detail || '応答を待っています…'}/>
      </Show>
    </div>
    <SessionRequests state={requests}/>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={props.selected} fallback={<small>{props.name}</small>}>
      <details><summary>選択範囲（{props.selected.length}文字）</summary><pre>{props.selected}</pre></details>
    </Show>
    <textarea ref={input} rows={3} aria-label="ファイルへの質問" value={text()} readonly={failed() || busy()}
      onInput={e => setText(e.currentTarget.value)} placeholder="質問"
      onKeyDown={e => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter' && !e.shiftKey && !e.altKey) {
          e.preventDefault(); if (!e.repeat) void send();
        } else if (e.key === 'Escape' && !e.repeat) { e.preventDefault(); e.stopPropagation(); close(); }
      }}/>
    <button class="primary" disabled={locked() || !text().trim()} onClick={() => void send()}>
      {failed() ? '同じ内容で再試行' : busy() ? '送信中…' : '送信'}
    </button>
  </aside>;
}
