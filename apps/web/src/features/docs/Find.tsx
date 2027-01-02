import { Choice } from '../../Choice';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';
import { allowed, explicitBlank, label, typedBlock, type Doc, type Branch } from './model';
import { outlineError, replaceTitles, type TitleChange } from './outlineActions';
import type { Lines } from './inline';
import type { Tree } from './resources';
import s from './docs.module.css';

type History = TitleChange[][];
export function createReplacements(screen:ScreenProps,tree:Tree) {
  const [busy,setBusy] = createSignal(false);
  const [error,setError] = createSignal('');
  const [undo,setUndo] = createSignal<History>([]);
  const [redo,setRedo] = createSignal<History>([]);
  const controller = new AbortController();
  let locked = false;
  onSettled(() => () => controller.abort());
  function remember(changes: TitleChange[]) {
    setUndo(previous => [...previous.slice(-19),changes]);
    setRedo([]);
  }
  function reset() { setError(''); }
  async function apply(changes:TitleChange[],direction?:'undo'|'redo') {
    if (locked || !changes.length || !screen.online) return;
    locked = true;
    setBusy(true);
    reset();
    const release = screen.registerGuard(() => false);
    try {
      const inverse = await replaceTitles(tree,changes,controller.signal);
      if (!direction) remember(inverse);
      else {
        const [from,to] = direction === 'undo' ? [setUndo,setRedo] : [setRedo,setUndo];
        // The preceding history item can be replayed only against the
        // revision produced by this exact inverse, never a later remote edit.
        from(previous => {
          const next = previous.slice(0,-1);
          const revisions = new Map(inverse.map(change => [change.before.id,change.before]));
          for (let i=next.length-1;i>=0 && revisions.size;i--) {
            next[i] = next[i]!.map(change => {
              const current = revisions.get(change.before.id);
              revisions.delete(change.before.id);
              return current?.title === change.before.title ? {...change,before:current} : change;
            });
          }
          return next;
        });
        to(previous => [...previous,inverse]);
      }
      showFeedback(changes.length + '件' + (direction === 'undo' ? 'を元に戻しました。' :
        direction ? 'をやり直しました。' : 'を置換しました。'));
    } catch (reason) {
      if (!controller.signal.aborted) setError(outlineError(reason));
    } finally {
      release();
      locked = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return {error,reset,busy,apply,remember,
    undo: () => undo().at(-1),redo: () => redo().at(-1)};
}
export type Replacements = ReturnType<typeof createReplacements>;

export function Find(props:{tree:Tree; rootId:string; lines:Lines; hidden?:ReadonlySet<string> | undefined; replace:boolean; close:()=>void; online:boolean; history:Replacements}) {
  const [query,setQuery] = createSignal('');
  const [replacement,setReplacement] = createSignal('');
  const [all,setAll] = createSignal(false);
  const [index,setIndex] = createSignal(0);
  const [armed,setArmed] = createSignal<TitleChange[]>();
  let field!: HTMLInputElement;
  const scope = createMemo(() => {
    const entries = new Map<string,{node:Doc;text:string;editable:boolean;path:string[];heading?:boolean}>();
    const pending:string[]=[];
    const failed:string[]=[];
    let loading=0;
    const current=props.tree.status(props.rootId)?.page?.parent;
    if (current && query()) {
      const root=current;
      const workspace=all();
      const seen=new Set<string>();
      function include(node:Doc,page:Branch,path:string[]) {
        const kind=node.body_json?.block_type;
        const text=typedBlock(node) ? String(node.body_json?.content ?? '') : label(node,page.parent);
        const editable=!!node.parent_id && node.node_type==='node' && !node.system_key && !typedBlock(node) &&
          (kind==null || ['paragraph','heading_1','heading_2','heading_3'].includes(String(kind))) &&
          allowed(node,'title',page.parent ? [...page.ancestors,page.parent] : page.ancestors);
        entries.set(node.id,{node,text,editable,path});
      }
      // Follow only children of the selected page, never cached siblings sharing a root_page_id.
      function visit(id:string,path:string[]) {
        if(seen.has(id))return;
        seen.add(id);
        const status=props.tree.status(id);
        const page=status?.page;
        if(status?.error)failed.push(id);
        else if(status?.loading)loading++;
        else if(!page || page.next_cursor)pending.push(id);
        if(!page || page.parent?.docs_library_id!==current?.docs_library_id)return;
        const children=new Set(page.has_children_ids);
        if(!path.length && page.parent) {
          entries.set('heading:'+id,{node:page.parent,text:label(page.parent,page.ancestors.at(-1)),editable:false,path,heading:true});
          if(typedBlock(page.parent))include(page.parent,page,path);
        }
        for(const node of page.nodes) {
          if(node.docs_library_id!==current?.docs_library_id || props.hidden?.has(node.id))continue;
          include(node,page,path);
          if(children.has(node.id) && node.node_type==='node' && node.project_id===root.project_id &&
            (!node.root_page_id || node.root_page_id===(root.root_page_id || root.id)))
            visit(node.id,[...path,node.id]);
        }
      }
      if(workspace) {
        for(const page of props.tree.loaded())for(const node of page.nodes)
          if(node.docs_library_id===current.docs_library_id)include(node,page,[]);
      } else visit(current.id,[]);
    }
    return {entries:[...entries.values()],pending,failed,loading,ready:!!current && !loading && !pending.length && !failed.length};
  });
  function load(id:string) {
    void props.tree.load(id,props.tree.status(id)?.page ? 'more':'expand');
  }
  createEffect(()=>({scan:scope(),online:props.online}),({scan,online})=>{
    if(online)scan.pending.slice(0,Math.max(0,4-scan.loading)).forEach(load);
  });
  const matches = createMemo(() => {
    const needle = query();
    if (!needle) return [];
    const pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi');
    return scope().entries.flatMap(({node,text,editable,path,heading}) => {
      if (explicitBlank(node)) return [];
      const found = Array.from(text.matchAll(pattern));
      return found.length ? [{node,text,editable,path,found,heading}] : [];
    });
  });
  const hits = createMemo(() => matches().flatMap(({node,text,path,found,heading}) => found.map(match => ({id:heading ? null : node.id,text,path,start:match.index,length:match[0].length}))));
  const changes = createMemo(() => matches().flatMap(({node,found,editable}) => {
    if (!editable) return [];
    let title = '';
    let pos = 0;
    for (const match of found) {
      title += node.title.slice(pos,match.index) + replacement();
      pos = match.index + match[0].length;
    }
    title += node.title.slice(pos);
    return title === node.title ? [] : [{before:node,title}];
  }));
  const position = () => Math.min(index(),Math.max(0,hits().length-1));
  const hit = createMemo(() => hits()[position()]);
  function step(direction:number) {
    const count = hits().length;
    if (count) setIndex((position()+direction+count)%count);
  }
  function reset() {
    setArmed(undefined);
    setIndex(0);
    props.history.reset();
  }
  function replace() {
    const approved = confirming();
    if (!approved) { setArmed(changes()); return; }
    setArmed(undefined);
    if(approved===changes() && scope().ready)props.lines.following(()=>untrack(()=>{
      if(approved===changes() && scope().ready)void props.history.apply(approved);
    }));
  }
  const marks=createMemo(()=>{
    const current=hit();
    return current ? {path:current.path,hits:hits(),index:position()} : undefined;
  });
  createEffect(()=>props.replace,()=>{
    setArmed(undefined);
    field.focus();
    field.select();
  });
  onSettled(()=>{
    props.lines.setMarks({read:marks});
    return ()=>props.lines.setMarks(undefined);
  });
  const confirming=()=>armed()===changes() ? armed() : undefined;
  return <section data-docs-find="" class={s.find} aria-label={props.replace ? '検索置換' : 'ページ内検索'} onKeyDown={event => {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === 'Escape') { event.preventDefault(); props.close(); }
    if (event.key === 'Enter' && event.target === field) { event.preventDefault(); step(event.shiftKey ? -1 : 1); }
  }}>
    <input aria-label="検索" placeholder="検索" ref={field} value={query()} onInput={event => {reset();setQuery(event.currentTarget.value);}}/>
    <Show when={query()}>
      <span aria-live="polite">{scope().ready || hits().length ? (hits().length ? position()+1 : 0)+' / '+hits().length : ''}
        {!scope().ready && (scope().failed.length || !props.online ? '未完了' : '検索中…')}</span>
    </Show>
    <Show when={hits().length > 1}>
      <button aria-label="前へ" title="前へ（Shift＋Enter）" onClick={() => step(-1)}>↑</button>
      <button aria-label="次へ" title="次へ（Enter）" onClick={() => step(1)}>↓</button>
    </Show>
    <div class={s.findScope}>
      <Choice label="範囲" value={all() ? 'workspace' : 'page'} onChange={value => {reset();setAll(value === 'workspace');}}
        options={[{value:'page',label:'現在ページ'},{value:'workspace',label:'読み込み済みの段落'}]}/>
    </div>
    <button aria-label="検索を閉じる" title="検索を閉じる（Esc）" onClick={() => props.close()}>×</button>
    <Show when={scope().failed.length > 0 && props.online}>
      <button onClick={()=>scope().failed.slice(0,4).forEach(load)}>再試行</button>
    </Show>
    <Show when={props.replace}>
      <div class={s.replaceRow}>
        <input aria-label="置換" placeholder="置換" value={replacement()} onInput={event => {reset();setReplacement(event.currentTarget.value);}}/>
        <button class="primary" disabled={!props.online || !scope().ready || props.history.busy() || !changes().length || changes().length > 200}
          onClick={replace}>{confirming() ? '置換を確定' : 'すべて置換'}</button>
        <Show when={changes().length > 200}><small role="alert">一度の置換は200件までです。</small></Show>
      </div>
    </Show>
    <Show when={all()}>
      <Show when={hit()}>{entry => <p>
        {entry().text.slice(0,entry().start)}<mark>{entry().text.slice(entry().start,entry().start+entry().length)}</mark>
        {entry().text.slice(entry().start+entry().length)}
      </p>}</Show>
    </Show>
    <Show when={confirming()}>{approved =>
      <div class={s.replacements}>
        <strong>{approved().length}件の段落を変更します</strong>
        <For each={approved()}>{change => <p><del>{change.before.title}</del> → <ins>{change.title || '空行'}</ins></p>}</For>
        <button onClick={reset}>キャンセル</button>
      </div>}
    </Show>
  </section>;
}
