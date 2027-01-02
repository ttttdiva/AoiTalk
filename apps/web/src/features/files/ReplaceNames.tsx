import { createSignal, For, onSettled, Show } from 'solid-js';
import { Modal } from './Controls';
import { segment, type Entry, type Search } from './locations';
import type { Change, Replacement } from './replacement';
import css from './files.module.css';

export function ReplaceNames(props:{
  query:Search; rows:Entry[]; truncated:boolean; close:()=>void; submit:(changes:Change[])=>void;
}) {
  const [text,setText] = createSignal('');
  const [ready,setReady] = createSignal<Change[]>([]);
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  let worker:Worker | undefined;
  let timer:number | undefined;
  function stop() {
    clearTimeout(timer);
    worker?.terminate();
    worker = undefined;
  }
  onSettled(() => () => stop());
  function preview() {
    stop();
    setError('');
    setReady([]);
    setBusy(true);
    const fail = (message:string) => { stop(); setBusy(false); setError(message); };
    try {
      // Untrusted regular expressions never execute on the UI thread.
      const job = new Worker(new URL('./replace.worker.ts',import.meta.url),{type:'module'});
      worker = job;
      timer = window.setTimeout(() => fail('検索がタイムアウトしました。'),2500);
      job.onerror = () => fail('置換結果を計算できませんでした。');
      job.onmessage = (event: MessageEvent<{rows?:Change[];error?:string}>) => {
        if (job !== worker) return;
        const changes = event.data.rows;
        if (!changes?.length) { fail(event.data.error || '置換対象がありません。'); return; }
        try { for (const row of changes) segment(row.next); }
        catch { fail('変更できないファイル名があります。'); return; }
        stop();
        setBusy(false);
        setReady(changes);
      };
      const request:Replacement = {rows:props.rows.map(({path,name}) => ({path,name})),
        query:props.query.q,value:text(),regex:!!props.query.regex};
      job.postMessage(request);
    } catch { fail('置換結果を計算できませんでした。'); }
  }
  return <Modal title="検索結果の名前を置換" close={props.close}>
    <form class={css.form} onKeyDown={event => {
      if (!event.isComposing && event.keyCode !== 229 && event.repeat && event.key === 'Enter') event.preventDefault();
    }} onSubmit={e => {e.preventDefault();preview();}}>
      <p>検索語　{props.query.q}{props.query.regex ? '（正規表現）' : ''}</p>
      <label>置換後の文字列<input data-initial-field maxlength={255} value={text()} disabled={busy()}
        onInput={e => {setReady([]);setError('');setText(e.currentTarget.value);}}/></label>
      <Show when={props.truncated}><p role="status">検索上限に到達</p></Show>
      <button class="outline" disabled={busy()}>変更内容を確認</button>
    </form>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={ready().length}>
      <ol class={css.replacements}>
        <For each={ready()}>{item => <li>{item.path} → <strong>{item.next}</strong></li>}</For>
      </ol>
      <button class="primary" onClick={() => props.submit(ready())}>{ready().length}件の名前を変更</button>
    </Show>
  </Modal>;
}
