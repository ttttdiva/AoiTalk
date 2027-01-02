import { Undo } from './Undo';
import { chatTime } from '../Time';
import { createMemo, createSignal, For, lazy, Loading, Match, onSettled, Show, Switch, untrack } from 'solid-js';
import { message } from '../../../platform';
import type { Made, Schema, WorkApi } from '../api';
import { Empty } from '../Empty';
import { Failed } from '../Failed';
import { pointAt } from '../point';
import type { SideProps } from '../Side';
import { Skeleton } from '../Skeleton';
import { createVersions } from './versions';
import { highlight, lineRef, type FileChange } from './diffLines';
import css from './diff.module.css';

const Full=lazy(()=>import('./diffFull'));
type Target = Schema['DiffRef'] | undefined;
type Comparison = {api:WorkApi; current:Made; prior:Made|undefined; target:Target};

export default function Diff(props:SideProps) {
  return <Show when={props.id} fallback={<Empty>{props.target?.quote || '差分の版が見つかりません。'}</Empty>}>
    <Versions {...props}/>
  </Show>;
}

function Versions(props:SideProps) {
  const target=untrack(()=>props.target?.kind==='diff' ? props.target : undefined);
  const versions=createVersions(props);
  let select!:HTMLSelectElement;
  return <section class={css.panel}>
    <Show when={versions.stale() && !versions.error()}>
      <p role="status">{props.screen.online?'新しい版があります。':'オフラインです。'}</p>
    </Show>
    <Show when={versions.error()}><Failed reason={versions.error()} retry={versions.reload}/></Show>
    <Show when={versions.loading() && !versions.selected()}><Skeleton/></Show>
    <Show when={versions.selected()?.id} keyed>{id=>{
      const current=untrack(()=>versions.selected()!);
      const earlier=untrack(()=>versions.versions().filter(v=>v.version<current.version));
      const last=earlier.find(v=>v.seen);
      const [base,setBase]=createSignal(untrack(()=>target && id===props.id ? '' : last?.id??''));
      return <>
        <Undo item={versions.selected()!} screen={props.screen}/>
        <Show when={versions.versions().length>1}>
          <div class={css.tools}>
            <select ref={select} aria-label="表示する版" value={base()} onChange={e=>{
              const value=e.currentTarget.value;
              if (value.startsWith('show:')) {
                versions.select(value.slice(5));
                onSettled(()=>select.focus({preventScroll:true}));
              } else setBase(value);
            }}>
              <optgroup label="比較の範囲">
                <option value="">最初から第{current.version}版まで</option>
                <For each={earlier}>{v=><option value={v.id}>{v===last?'前に見た':''}第{v.version}版から第{current.version}版まで</option>}</For>
              </optgroup>
              <optgroup label="別の版を見る">
                <For each={versions.versions().filter(v=>v.id!==id)}>{v=>
                  <option value={'show:'+v.id}>第{v.version}版</option>}
                </For>
              </optgroup>
            </select>
          </div>
        </Show>
        <Show when={base() || 'initial'} keyed>{key=>
          <Files api={versions.api} current={current} prior={earlier.find(v=>v.id===key)} target={id===props.id?target:undefined}/>
        }</Show>
      </>;
    }}</Show>
  </section>;
}

function Files(props:Comparison) {
  const [files,setFiles]=createSignal<FileChange[]>();
  const [selected,select]=createSignal(untrack(()=>props.target?.path));
  const [error,setError]=createSignal('');
  const [unseen,setUnseen]=createSignal(false);
  const active=()=>files()?.find(f=>f.path===selected())??files()?.[0];
  let disposed=false, pending=false;
  async function seen() {
    if (pending || props.current.seen) return;
    pending=true;setUnseen(false);
    try {await props.api.seen(props.current.id);}
    catch {setUnseen(true);}
    finally {pending=false;}
  }
  async function load() {
    setError('');
    try {
      const diff=await props.api.diff(props.current.id,{...(props.prior && {since:props.prior.version})});
      if (disposed) return;
      setFiles(diff.files);
      void seen();
    } catch (e) {setError(message(e));}
  }
  onSettled(()=>{void load();return ()=>{disposed=true;};});
  return <Switch fallback={<Skeleton/>}>
    <Match when={error()}><Failed reason={error()} retry={load}/></Match>
    <Match when={files()}>
      <Show when={unseen()}><p role="alert">既読を保存できませんでした。<button onClick={seen}>再試行</button></p></Show>
      <div class={css.list}>
        <For each={files()} fallback={<Empty>この間の変更はありません。</Empty>}>{file=>
          <button class={css.file} aria-pressed={file===active()?'true':'false'} title={file.path} onClick={()=>select(file.path)}>
            <span>{file.old_path && file.old_path+' → '}{file.path}</span>
            <Show when={file.change!=='changed'}><small>{{added:'追加',changed:'',deleted:'削除',renamed:'改名'}[file.change]}</small></Show>
            <small>{file.handle||props.current.handle}</small>
            <Show when={files()?.length===1 && file.handle===props.current.handle}>
              <time datetime={props.current.at} title={new Date(props.current.at).toLocaleString('ja-JP')}>
                {chatTime(props.current.at)}
              </time>
            </Show>
            <Show when={!file.binary}><span class={css.plus}>+{file.added}</span><span class={css.minus}>−{file.removed}</span></Show>
          </button>
        }</For>
      </div>
      <Show when={active()} keyed>{file=><Body {...props} file={file}/>}</Show>
    </Match>
  </Switch>;
}

function Body(props:Comparison & {file:FileChange}) {
  const file=untrack(()=>props.file);
  const [data,setData]=createSignal(file);
  const [busy,setBusy]=createSignal(false), [error,setError]=createSignal('');
  const [context,setContext]=createSignal(3);
  const [full,setFull]=createSignal(false);
  let pending=false;
  async function more() {
    if (pending) return;
    pending=true;setBusy(true);setError('');
    const next=data().cut ? 3 : Math.min(100,context()*5);
    try {
      const result=await props.api.diff(props.current.id,{path:file.path,context:next,...(props.prior && {since:props.prior.version})});
      const updated=result.files.find(f=>f.path===file.path);
      if (!updated) throw new Error('この版にファイルがありません。');
      if (updated.cut) {setFull(true);return;}
      setData(updated);setContext(next);
    } catch (e) {setError(message(e));}
    finally {pending=false;setBusy(false);}
  }
  const image=/\.(png|jpe?g|gif|webp|avif|svg|bmp|ico)$/i.test(file.path);
  return <Switch>
    <Match when={image}>
      <div class={css.images}>
        <Show when={file.change!=='added'}>
          <Picture label="変更前" url={props.api.contentUrl(props.prior?.id??props.current.id,
            {path:file.old_path??file.path,side:props.prior?'new':'old'})}/>
        </Show>
        <Show when={file.change!=='deleted'}>
          <Picture label="変更後" url={props.api.contentUrl(props.current.id,{path:file.path,side:'new'})}/>
        </Show>
      </div>
    </Match>
    <Match when={file.binary}><Empty>バイナリファイルです。</Empty></Match>
    <Match when={!file.cut && !file.hunks?.length}><Empty>本文に変更はありません。</Empty></Match>
    <Match when={full()}><Loading fallback={<Skeleton/>}><Full {...props}/></Loading></Match>
    <Match when={data()} keyed>{change=>
      <>
        <Show when={!change.cut}>
          <Lines id={props.current.id} file={change} target={props.target}/>
        </Show>
        <Show when={error()}><p role="alert">{error()}</p></Show>
        <Show when={change.cut || (change.change!=='added' && change.change!=='deleted' && context()<100)}>
          <button class={css.more} disabled={busy()} onClick={more}>
            {busy()?'読み込み中…':error()?'再試行':change.cut?'長い差分を読む':'周りの行を開く'}
          </button>
        </Show>
      </>
    }</Match>
  </Switch>;
}

function Picture(props:{label:string;url:string}) {
  const [error,setError]=createSignal(false);
  return <figure><figcaption>{props.label}</figcaption>
    <Show when={!error()} fallback={<Failed reason="画像を読めませんでした。" retry={()=>setError(false)}/>}>
      <img alt={props.label} src={props.url} onError={()=>setError(true)}/>
    </Show>
  </figure>;
}

function Lines(props:{id:string;file:FileChange;target:Target}) {
  const target=untrack(()=>props.target?.path===props.file.path ? props.target : undefined);
  const all=untrack(()=>props.file.hunks!.flatMap(h=>h.lines));
  const first=target ? all.findIndex(l=>l[target.side]===target.line) : -1;
  const last=target?.end ? all.findIndex(l=>l[target.side]===target.end) : first;
  const [limit,setLimit]=createSignal(Math.max(300,first+100));
  const starts=new Set(untrack(()=>props.file.hunks!.slice(1).map(h=>h.lines[0])));
  const marks=createMemo(()=>highlight(all.slice(0,limit())));
  const [cursor,setCursor]=createSignal(Math.max(0,first));
  const [range,setRange]=createSignal([first,Math.max(first,last)]);
  let origin=Math.max(0,first);
  let list!:HTMLDivElement;
  let pointer:number|undefined;
  const button=(i:number)=>list.querySelector<HTMLButtonElement>('[data-line="'+i+'"]')!;
  onSettled(()=>{if (first>=0) button(first)?.scrollIntoView?.({block:'nearest'});});
  function move(i:number,extend:boolean) {
    if (!extend) origin=i;
    setCursor(i);setRange([Math.min(origin,i),Math.max(origin,i)]);
  }
  function open(i:number) {
    const anchor=button(i);
    anchor.focus({preventScroll:true});
    pointAt(lineRef(props.id,props.file.path,all,origin,i),{anchor});
  }
  function key(e:KeyboardEvent,i:number) {
    if (e.isComposing || e.keyCode===229) return;
    if (e.key==='Enter') {e.preventDefault();if (!e.repeat) open(i);return;}
    if (e.key!=='ArrowUp' && e.key!=='ArrowDown') return;
    e.preventDefault();
    const next=i+(e.key==='ArrowUp'?-1:1);
    if (next<0 || next>=all.length) return;
    if (next>=limit()) setLimit(n=>n+300);
    if (i!==cursor()) origin=i;
    move(next,e.shiftKey);
    onSettled(()=>button(next)?.focus());
  }
  function hit(e:PointerEvent) {
    const row=document.elementFromPoint(e.clientX,e.clientY)?.closest<HTMLElement>('[data-line]');
    if (row && list.contains(row)) return Number(row.dataset.line);
  }
  return <>
    <div ref={list} class={css.lines} role="group" aria-label="差分の行" onPointerMove={e=>{
      if (e.pointerId!==pointer) return;
      const i=hit(e);
      if (i!=null && i!==cursor()) move(i,true);
    }} onPointerCancel={()=>{pointer=undefined;}} onPointerUp={e=>{
      if (pointer!==e.pointerId) return;
      pointer=undefined;
      const i=hit(e);
      if (i!=null) move(i,true);
    }} onClick={e=>{
      // The click follows pointerup on the capture target. Opening earlier dismisses the dialog.
      if (e.detail && document.elementFromPoint(e.clientX,e.clientY)?.closest('[data-line]')===button(cursor())) open(cursor());
    }}>
      <For each={all.slice(0,limit())}>{(line,i)=>
        <button class={css.line} data-gap={starts.has(line) || undefined} data-kind={line.kind} data-line={i()} tabindex={cursor()===i()?0:-1}
          aria-pressed={i()>=range()[0]! && i()<=range()[1]!?'true':'false'}
          onPointerDown={e=>{
            if (e.button!==0 || !e.isPrimary) return;
            pointer=e.pointerId;list.setPointerCapture(pointer);move(i(),e.shiftKey);
          }}
          onClick={e=>{if (!e.detail) open(i());}} onKeyDown={e=>key(e,i())}>
          <span>{line.new??line.old}</span><span>{line.kind==='del'?'−':line.kind==='add'?'+':''}</span>
          <code><For each={marks().get(line)} fallback={line.text}>{part=>part.changed?<mark>{part.text}</mark>:part.text}</For></code>
        </button>
      }</For>
    </div>
    <Show when={limit()<all.length}><button class={css.more} onClick={()=>setLimit(n=>n+300)}>続きを表示（残り{all.length-limit()}行）</button></Show>
  </>;
}
