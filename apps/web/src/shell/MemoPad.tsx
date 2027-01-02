import { createSignal, onSettled, Show } from 'solid-js';
import { api, json, type ScreenProps } from '../platform';
import { createCompletion } from './Snippets';
import { changeHeading } from './heading';
import styles from './shell.module.css';

const path = '/api/explorer/memo';

export default function MemoPad(props: { register: ScreenProps['registerGuard']; close: () => void }) {
  // Input and close can run before Solid commits a signal update. Read the live textarea.
  const [loaded, setLoaded] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  const [failure, setFailure] = createSignal('');
  const completion = createCompletion();
  let field!: HTMLTextAreaElement;
  let composing = false;
  let saved = '';
  let closing = false;
  let writing = false;
  let timer: number | undefined;
  let pendingLoad: string | undefined;
  // Signal reads can lag the commit that sets them; save/close decisions
  // use these plain mirrors so they act on the load that just finished.
  let ready = false;
  let failed = false;
  const controller = new AbortController();
  const signal = controller.signal;

  // The pad is focusable and editable before the memo arrives, so typing
  // right after Alt+P is never lost to the screen behind it. Text entered
  // during the load is kept and appended after the stored memo; the merge
  // waits for IME composition to finish so it cannot cancel composition.
  function applyLoad(content: string) {
    const typed = field.value;
    const start = field.selectionStart;
    const end = field.selectionEnd;
    saved = content;
    if (typed) {
      const separator = saved && !saved.endsWith('\n') && !typed.startsWith('\n') ? '\n' : '';
      const offset = saved.length + separator.length;
      field.value = saved + separator + typed;
      completion.close();
      if (document.activeElement === field) {
        field.setSelectionRange(offset + start, offset + end);
        field.scrollTop = field.scrollHeight;
      }
    } else {
      field.value = saved;
      if (document.activeElement === field) {
        field.setSelectionRange(saved.length, saved.length);
        field.scrollTop = field.scrollHeight;
      }
    }
    ready = true;
    setLoaded(true);
    if (closing || field.value !== saved) void save();
  }

  async function load() {
    failed = false;
    setFailure('');
    try {
      const data = await api<{success:boolean;content:string}>(path, {signal});
      if (signal.aborted) return;
      if (!data.success || typeof data.content !== 'string') throw new Error();
      if (composing) pendingLoad = data.content;
      else applyLoad(data.content);
    } catch {
      if (!signal.aborted) { closing = false; failed = true; setFailure('メモを読み込めません。'); }
    }
  }

  // Never allow an older PUT to finish after a newer one. Edits made while
  // saving are flushed before close, and a failed save leaves the pad open.
  async function save() {
    clearTimeout(timer);
    if (writing || !ready) return;
    writing = true;
    setSaving(true);
    setFailure('');
    try {
      while (!signal.aborted && saved !== field.value) {
        const content = field.value;
        const reply = await api<{success:boolean}>(path, {...json('PUT', {content}), signal});
        if (!reply.success) throw new Error();
        saved = content;
      }
      if (closing && !signal.aborted) props.close();
    } catch {
      closing = false;
      if (!signal.aborted) setFailure('保存できません。入力内容を残しています。');
    } finally {
      writing = false;
      if (!signal.aborted) setSaving(false);
    }
  }
  function input() {
    clearTimeout(timer);
    timer = window.setTimeout(() => void save(), 1000);
  }
  function dismiss() {
    if (ready) { closing = true; void save(); }
    else if (!field.value && pendingLoad === undefined) props.close();
    // Text typed before the load finished must be merged and saved first;
    // applyLoad (or a retry after a failed load) completes the close.
    else { closing = true; if (failed) void load(); }
  }
  onSettled(() => {
    const before = document.activeElement;
    const clean = () => !writing && field.value === saved;
    const unregister = props.register(clean);
    const unload = (event: BeforeUnloadEvent) => { if (!clean()) event.preventDefault(); };
    window.addEventListener('beforeunload', unload);
    field.focus({preventScroll: true});
    void load();
    return () => {
      clearTimeout(timer);
      controller.abort();
      unregister();
      window.removeEventListener('beforeunload', unload);
      if (before instanceof HTMLElement && before.isConnected) before.focus({preventScroll:true});
    };
  });

  return <aside data-memo-pad aria-label="メモ帳" class={styles.pad} onKeyDown={e => {
    if (composing || e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
    if (e.key === 'Escape' || (e.altKey && e.key.toLowerCase() === 'p')) {
      e.preventDefault();
      dismiss();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      void save();
    }
  }}>
    <header><strong>メモ帳</strong><span role="status">{saving() ? '保存中…' : !loaded() && !failure() ? '読み込み中…' : ''}</span>
      <button data-close-pad onClick={dismiss}>閉じる</button>
    </header>
    <textarea ref={field} aria-label="メモの内容" autofocus placeholder="メモを入力…"
      onKeyDown={e => {
        if (composing || e.isComposing || e.keyCode === 229) return;
        completion.key(e);
        if (!e.defaultPrevented) changeHeading(e.currentTarget,e,input);
      }}
      onBlur={completion.close} onClick={completion.close} onCompositionStart={() => { composing = true; completion.close(); }}
      onCompositionEnd={e => {
        composing = false;
        if (pendingLoad !== undefined) { const content = pendingLoad; pendingLoad = undefined; applyLoad(content); }
        completion.input(e.currentTarget);
      }}
      onInput={e => {input();if(!composing && !e.isComposing) completion.input(e.currentTarget);}}/>
    {completion.list()}
    <Show when={failure()}><p role="alert">{failure()}
      <button onClick={() => ready ? void save() : void load()}>再試行</button>
    </p></Show>
  </aside>;
}
