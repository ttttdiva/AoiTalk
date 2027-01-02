import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { chatTime } from '../work/Time';
import { message } from '../../platform';
import type { Schema } from '../work/api';
import type { Context } from './Questions';
import css from './today.module.css';

type Entry=Schema['DiaryEntry'];

function Line(props:Context & {row:Entry}) {
  const [open,setOpen]=createSignal(false);
  const [detail,setDetail]=createSignal<Entry>();
  const [error,setError]=createSignal('');
  const [busy,setBusy]=createSignal('');
  let pending=false;
  async function load(undo=false) {
    if (pending) return;
    pending=true;
    setBusy(undo?'戻しています…':'読み込み中…');
    setError('');
    const api=props.work.api;
    try {
      const row=await (undo?api.undoEntry(props.row.id):api.entry(props.row.id));
      setDetail({...row});
      if (undo) void props.work.reload();
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy('');}
  }
  createEffect(()=>open() && props.screen.online && props.row.state,state=>{
    if (state) void untrack(()=>load());
  });
  let trigger!:HTMLButtonElement;
  return <article class={css.entry} onKeyDown={e=>{
    if (e.key==='Escape' && !e.isComposing && open()) {e.preventDefault();setOpen(false);trigger.focus();}
  }}>
    <button ref={trigger} class={css.line} aria-expanded={open()?'true':'false'} onClick={()=>setOpen(v=>!v)}>
      <Show when={props.row.at}>{at=><time datetime={at()}>{chatTime(at())}</time>}</Show>
      <span>{props.row.text}{!open() && (detail()?.state??props.row.state)==='undone' && '（元に戻しました）'}</span>
    </button>
    <Show when={open()}>
      <Show when={!props.screen.online && !detail()}><p role="status">オフライン</p></Show>
      <Show when={busy()}><p role="status">{busy()}</p></Show>
      <Show when={error()}><p role="alert">{error()} <button onClick={()=>load()}>再試行</button></p></Show>
      <Show when={detail()}>{entry=><div class={css.detail}>
        <For each={entry().effects} fallback={<p>{entry().text}</p>}>{effect=><div>
          <strong>{effect.label}</strong>
          <dl><dt>変更前</dt><dd>{effect.before??'なし'}</dd><dt>変更後</dt><dd>{effect.after??'なし'}</dd></dl>
          <Show when={effect.changed_since}><p>その後に変更されたため、今の内容を残しました。</p></Show>
        </div>}</For>
        <Show when={entry().error}><p role="alert">{entry().error}</p></Show>
        <Show when={entry().state==='undone'}><p role="status">元に戻しました</p></Show>
        <Show when={entry().can_undo}>
          <button class="outline" disabled={!!busy() || !props.screen.online} onClick={()=>load(true)}>元に戻す</button>
        </Show>
      </div>}</Show>
    </Show>
  </article>;
}

export function Diary(props:Context) {
  const [older,setOlder]=createSignal<Entry[]>([]);
  const [more,setMore]=createSignal<boolean>();
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const lines=createMemo<Entry[]>((previous=[])=>{
    const current=props.work.today()?.diary??[];
    // A new line pushes the twentieth line out of Today's window, not out of the diary.
    const rows=new Map<string,Entry>();
    for (const row of current) rows.set(row.id,row);
    if (current.length>=20) for (const row of previous) if (!rows.has(row.id)) rows.set(row.id,row);
    for (const row of older()) if (!rows.has(row.id)) rows.set(row.id,row);
    return [...rows.values()];
  });
  let pending=false;
  async function earlier() {
    if (pending) return;
    pending=true;
    setBusy(true);
    setError('');
    try {
      const before=lines().at(-1)?.at;
      const page=await props.work.api.diary(before?{before}:{});
      setOlder(rows=>[...rows,...page.entries]);
      setMore(page.more);
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy(false);}
  }
  return <section><h2>AoiDots の日記</h2>
    <For each={lines()} keyed={r=>r.id} fallback={<p class={css.empty}>日記はまだありません。</p>}>
      {row=><Line {...props} row={row()}/>}
    </For>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={more()??lines().length>=20}>
      <button disabled={busy() || !props.screen.online} class={css.quiet} onClick={earlier}>
        {busy()?'読み込み中…':error()?'再試行':'もっと前'}</button>
    </Show>
  </section>;
}
