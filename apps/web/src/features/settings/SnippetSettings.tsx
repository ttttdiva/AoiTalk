import { createDragReorder } from '../operations/DragReorder';
import { createMemo, createSignal, For, Show, untrack, useContext } from 'solid-js';
import { api, ApiError, json, type ScreenProps } from '../../platform';
import { Snippets, parseSnippets, type Library, type Snippet, type SnippetStatus } from '../../shell/Snippets';
import { Empty, SkeletonRows, Table } from './Section';
import { createAutosave } from './autosave';
import css from './page.module.css';

function entry(initial:Snippet={prefix:'',body:''}) {
  const [read,set]=createSignal({...initial});
  return {read,set};
}

export default function SnippetSettings(props:{screen:ScreenProps}) {
  const library=useContext(Snippets);
  const items = () => library?.read();
  const status = (): SnippetStatus => library?.status ? library.status() : (items() !== undefined ? 'ready' : 'error');
  const ready = createMemo(() => items() !== undefined);
  const errorText = () => {
    if (status() !== 'error') return '';
    const raw = library?.error?.() || '';
    if (!raw) return '定型文を取得できませんでした。';
    return raw.includes('定型文') ? raw : `定型文を取得できませんでした。${raw}`;
  };
  // library の中身が保存のたびに差し替わっても行を作り直さない。取得完了後に初期値を1回だけ読む。
  return <Show when={library} fallback={<Empty title="定型文を取得できませんでした" />}>
    <>
      <Show when={errorText()}>
        <p role="alert" class={css.sourceError}>
          <span>{errorText()}</span>
          <Show when={library!.reload}>
            <button type="button" class="outline" onClick={() => library!.reload?.()}>定型文を再試行</button>
          </Show>
        </p>
      </Show>
      <Show when={ready()} fallback={<Show when={status() === 'loading'}><SkeletonRows rows={3} /></Show>}>
        <List library={library!} screen={props.screen} />
      </Show>
    </>
  </Show>;
}

function List(props:{library:Library;screen:ScreenProps}) {
  const initial=untrack(() => props.library.read() ?? []);
  let expected=initial;
  // 保存が送信中の間に pagehide で 2 回目の write() が呼ばれたとき、
  // 1 回目に送った内容を照合値として使うための退避。
  let inFlightExpected: Snippet[] | undefined;
  const [rows,setRows]=createSignal([...initial.map(entry),entry()]);
  // 登録済みが0件の間は案内を出し、入力途中の1文字目で入力行の位置が跳ねないようにする。
  const empty=() => rows().length === 1;
  const snapshot=()=>JSON.stringify(
    rows().slice(0,-1).map(row=>({...row.read(),prefix:row.read().prefix.trim()})),
  );
  const save=createAutosave(async()=>{
    if (!props.screen.online || !props.screen.user) throw new ApiError(400,'接続を確認してください。');
    const next=rows().slice(0,-1).map(row=>({...row.read(),prefix:row.read().prefix.trim()}));
    if (next.some(row=>!row.prefix || !row.body.trim())) throw new ApiError(400,'呼び出し名と本文を入力してください。');
    // 送信中の別呼び出し（pagehide の keepalive 再送）では、直前の送信内容を照合値にする。
    const expectedForRequest = inFlightExpected ?? expected;
    try {
      inFlightExpected = next;
      const result=await api<{settings:Record<string,unknown>}>('/api/users/me/settings',
        json('PATCH',{snippets:next,expected_snippets:expectedForRequest,expected_snippet_owner:props.screen.user.id}));
      const saved=parseSnippets(result.settings.snippets);
      if (!saved || saved.length!==next.length) throw new ApiError(502,'保存結果を確認できません。');
      expected=saved;
      props.library.replace(saved);
    } finally {
      // 次の通常保存はサーバー応答後の expected を使う。
      // ただし応答前に pagehide で再送が走った場合は、その再送が inFlightExpected を更新する。
      if (inFlightExpected === next) inFlightExpected = undefined;
    }
  }, { key: 'snippets', fingerprint: snapshot, initial: JSON.stringify(initial) }, () => {
    const staticValue = rows().slice(0,-1).map(row => row.read());
    return {
      label: '定型文', value: staticValue, display: `${staticValue.length}件`,
      restore(): void | false {
        if (staticValue.length < expected.length && !confirm('定型文を削除しますか？')) return false;
        setRows([...staticValue.map(entry), rows().at(-1)!]);
      },
    };
  });
  function move(index:number,delta:number) {
    const list=[...rows()];
    const [row]=list.splice(index,1);
    if (delta) list.splice(index+delta,0,row!);
    else if (!confirm('「'+row!.read().prefix+'」を削除しますか？')) return;
    setRows(list);
    queueMicrotask(()=>save.change(true));
  }
  const reorder = createDragReorder({ count: () => rows().length - 1, disabled: () => !props.screen.online, move: (from,to) => move(from,to-from) });
  return <>
    <Show when={empty()}>
      <Empty title="定型文はまだありません" />
    </Show>
    <Table columns="10rem minmax(0,2fr) minmax(0,1fr) 6.5rem 32px" headings={['呼び出し名','本文','説明','クイック送信','']}>
      <For each={rows()}>{(row,i)=>{
        const last=()=>i()===rows().length-1;
        function patch(change:Partial<Snippet>,immediate=false) {
          const value={...row.read(),...change};
          row.set(value);
          if (last()) {
            if (!value.prefix.trim() || !value.body.trim()) return;
            setRows(old=>[...old,entry()]);
          }
          if (immediate) queueMicrotask(()=>save.change(true));
          else save.change();
        }
        const events={onCompositionStart:save.onCompositionStart,onCompositionEnd:save.onCompositionEnd,onBlur:save.onBlur};
        return <div class={css.tr} {...reorder.row(() => last() ? -1 : i())}>
          <input {...events} aria-label="呼び出し名" placeholder={last() ? '新しい呼び出し名' : undefined} value={row.read().prefix} onInput={e=>patch({prefix:e.currentTarget.value})}/>
          <span class={css.f} data-l="本文"><textarea {...events} aria-label="本文" rows={1} placeholder={last() ? '挿入する本文' : undefined} value={row.read().body} onInput={e=>patch({body:e.currentTarget.value})}/></span>
          <span class={css.f} data-l="説明"><input {...events} aria-label="説明" placeholder={last() ? 'メモ（任意）' : undefined} value={row.read().description??''} onInput={e=>patch({description:e.currentTarget.value})}/></span>
          <span class={css.f} data-l="クイック送信"><input type="checkbox" aria-label="クイック送信" checked={!!row.read().quickAccess} onChange={e=>patch({quickAccess:e.currentTarget.checked},true)}/></span>
          <Show when={!last()} fallback={<span aria-hidden="true" />}>
            <button type="button" onClick={() => move(i(), 0)}>削除</button>
          </Show>
        </div>;
      }}</For>
    </Table>
    <Show when={save.error()}><p role="alert">{save.error()}</p></Show>
  </>;
}
