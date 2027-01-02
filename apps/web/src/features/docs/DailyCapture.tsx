import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { showDropdown } from '../../shell/layers';
import { createEffect, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import type { components } from '../../openapi';
import { idPart } from './api';
import { formatTime } from './model';
import s from './docs.module.css';

type Capture = components['schemas']['DailyCaptureResponse'];
type Submission = components['schemas']['DailyCaptureBody'];
type History = components['schemas']['DailyCaptureListResponse'];
const path = '/api/docs/daily-captures';
const labels = {queued:'保存済み・整理待ち', running:'保存済み・整理中', failed:'保存済み・整理に失敗',
  succeeded:'整理済み', undone:'整理を元に戻しました'};
const zone = new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit'});
export function captureDay(now = new Date()) {
  const parts = zone.formatToParts(now);
  return ['year','month','day'].map(key => parts.find(part => part.type === key)?.value).join('-');
}

export default function DailyCapture(props:{
  screen:ScreenProps; anchor:HTMLElement; open:boolean; close:()=>void; show:(id:string)=>void;
}) {
  let panel!:HTMLDialogElement;
  let field!:HTMLTextAreaElement;
  const [text,setText] = createSignal('');
  const [day,setDay] = createSignal(() => captureDay());
  const [list,setList] = createSignal<History>();
  const [loading,setLoading] = createSignal(false);
  const [readError,setReadError] = createSignal('');
  const [error,setError] = createSignal('');
  const [messageText,announce] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const [pending,setPending] = createSignal<Submission>();
  let reader:AbortController | undefined;
  let writing = false;
  const controller = new AbortController();
  const signal = controller.signal;
  function stopReading() {
    reader?.abort();
    reader = undefined;
    setLoading(false);
  }
  function refreshDate() {
    const today = captureDay();
    if (day() !== today) {
      stopReading();
      setDay(today);
      setList(undefined);
    }
    return today;
  }
  async function load() {
    if (writing || !props.open || !props.screen.online) return;
    const date = refreshDate();
    stopReading();
    const read = new AbortController();
    reader = read;
    setLoading(true);
    setReadError('');
    try {
      const data = await api<History>(path + '?day=' + date,{signal:read.signal,cache:'no-store'});
      if (read.signal.aborted) return;
      if (data?.day !== date || !Array.isArray(data.items) ||
          data.items.some(item => item.day !== date || item.docs_library_id !== data.docs_library_id))
        throw new ApiError(502,'今日のメモの履歴を確認できません。');
      setList(data);
    } catch (reason) {
      if (!read.signal.aborted) setReadError(message(reason));
    } finally {
      if (reader === read) { setLoading(false); reader = undefined; }
    }
  }
  function merge(item:Capture) {
    if (item.day !== captureDay()) return;
    setList(previous => ({
      day:item.day,day_node_id:item.day_node_id,docs_library_id:item.docs_library_id,
      library_name:previous?.library_name || 'Personal Library',
      items:[item,...(previous?.items ?? []).filter(row => row.id !== item.id &&
        row.docs_library_id === item.docs_library_id && row.day === item.day)]
        .sort((a,b) => b.created_at.localeCompare(a.created_at)),
    }));
  }
  async function write(item?:Capture, action?:'retry'|'undo') {
    if (writing || !props.screen.online || (!item && !pending() && !text().trim())) return;
    writing = true;
    stopReading();
    setBusy(true);
    setError('');
    announce('');
    try {
      const date = refreshDate();
      const key = list()?.day === date ? list()?.docs_library_id : undefined;
      const submission = item ? undefined : pending() ?? {
        day:date,content:text(),idempotency_key:crypto.randomUUID(),...(key && {docs_library_id:key}),
      };
      if (submission) setPending(submission);
      const result = item ? await api<Capture>(path + '/' + idPart(item.id) + '/' + action,{method:'POST',signal}) :
        await api<Capture>(path,{...json('POST',submission),signal});
      if (signal.aborted) return;
      if (!result?.id || !result.day_node_id || !result.node_id || !result.docs_library_id ||
          !Object.hasOwn(labels,result.status) || result.day !== (submission?.day ?? item?.day) ||
          (item && result.id !== item.id) || (submission?.docs_library_id && result.docs_library_id !== submission.docs_library_id))
        throw new ApiError(502,'保存結果が一致しません。');
      merge(result);
      window.dispatchEvent(new CustomEvent('aoitalk:daily-capture-saved',{
        detail:{dayNodeId:result.day_node_id,nodeId:result.node_id},
      }));
      if (submission) {
        setPending(undefined);
        setText('');
        announce(result.day + 'に原文を保存しました。');
        if (props.open) field.focus();
      } else announce(labels[result.status]);
    } catch (reason) {
      if (signal.aborted) return;
      if (!item && reason instanceof ApiError && reason.status >= 400 && reason.status < 500 && reason.status !== 408)
        setPending(undefined);
      setError(message(reason));
    } finally {
      writing = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  createEffect(() => props.open, open => {
    if (!open) return;
    const cleanup = showDropdown(panel, props.anchor);
    field.focus();
    return cleanup;
  });
  createEffect(() => ({open:props.open,online:props.screen.online}),({open,online}) => {
    if (!open) { stopReading(); return; }
    if (online) untrack(() => void load());
    else stopReading();
    const interval = window.setInterval(() => {
      if (document.hidden || writing || reader) return;
      const changed = day() !== captureDay();
      if (changed) refreshDate();
      if (changed || list()?.items?.some(item => item.status === 'queued' || item.status === 'running')) void load();
    },2500);
    return () => window.clearInterval(interval);
  });
  onSettled(() => {
    const protect = (event:BeforeUnloadEvent) => {
      if (writing || pending() || text().trim()) event.preventDefault();
    };
    window.addEventListener('beforeunload',protect);
    return () => {
      controller.abort();
      reader?.abort();
      window.removeEventListener('beforeunload',protect);
    };
  });
  function show(id:string) { props.close(); props.show(id); }
  return <dialog ref={panel} class={[s.dialog,s.daily]} data-daily-capture="" aria-label="今日のメモ"
    onCancel={event => {event.preventDefault();props.close();}}>
    <header class={s.dialogHeader}><h2>今日のメモ</h2>
      <button aria-label="今日のメモを閉じる" onClick={() => {props.anchor.focus({preventScroll:true});props.close();}}>閉じる</button>
    </header>
    <div class={s.inline}>
      <span>{list()?.library_name || 'Personal Library'}　{day()}</span>
      <Show when={list()?.day_node_id}>{id => <button onClick={() => show(id())}>今日のページを開く</button>}</Show>
    </div>
    <label class={s.form}>原文
      <textarea rows={4} maxlength={100000} value={text()} ref={field} aria-keyshortcuts="Control+Enter Meta+Enter"
        readonly={busy() || !!pending()}
        onInput={event => {setText(event.currentTarget.value);announce('');}}
        onKeyDown={event => {
          if (!event.isComposing && event.keyCode !== 229 && !event.repeat && (event.ctrlKey || event.metaKey) &&
              event.key === 'Enter') {event.preventDefault();void write();}
        }}/>
    </label>
    <div class={s.submit}>
      <button class="primary" disabled={!props.screen.online || busy() || (!text().trim() && !pending())} onClick={() => void write()}>
        {busy() ? '処理中…' : pending() ? '保存を再試行' : '今日のメモに保存'}
      </button>
    </div>
    <Show when={!props.screen.online}><p role="alert">オフラインです。</p></Show>
    <Show when={error()}><p role="alert">{error()} {pending() && '保存結果を確認できません。'}</p></Show>
    <Show when={messageText()}><p role="status">{messageText()}</p></Show>
    <header class={s.dialogHeader}><h3>保存履歴</h3>
      <RefreshOnReturn blocked={loading() || busy() || !props.screen.online} run={() => void load()}/>
    </header>
    <Show when={readError()}><p role="alert">{readError()}</p></Show>
    <Show when={!loading() && !readError() && list()?.items?.length === 0}>
      <small>今日保存したメモはありません。</small>
    </Show>
    <For each={list()?.items}>{item =>
      <article class={s.capture}>
        <div class={s.inline}><time>{formatTime(item.created_at)}</time><span>{labels[item.status]}</span></div>
        <p>{item.content}</p>
        <For each={item.changes}>{change =>
          <small>{change.kind === 'tag' ? 'タグ' : '参照'}　{change.label}{change.removed ? '（解除済み）' : ''}</small>}
        </For>
        <Show when={item.error_message}><p role="alert">{item.error_message}</p></Show>
        <Show when={item.undo_skipped_count > 0}><small>編集済みの {item.undo_skipped_count} 件を保持しました。</small></Show>
        <div class={s.inline}>
          <button onClick={() => show(item.day_node_id)}>今日のページで開く</button>
          <Show when={item.status === 'failed'}>
            <button disabled={busy() || !props.screen.online} onClick={() => void write(item,'retry')}>整理を再試行</button>
          </Show>
          <Show when={item.status === 'succeeded' && item.changes?.some(change => !change.removed)}>
            <button disabled={busy() || !props.screen.online} onClick={() => void write(item,'undo')}>この整理を元に戻す</button>
          </Show>
        </div>
      </article>}
    </For>
  </dialog>;
}
