import { ComboBox } from '../../shell/ComboBox';
import { Choice } from '../../Choice';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { hashFor } from '../../shell/routes';
import { browse, describe, properties, save, saveNode, search } from './api';
import type { Lines } from './inline';
import type { Edit } from './editor';
import {
  allowed, draftFrom, explicitBlank, fieldInput, formatTime, newNode, patchFor, titleError,
  type Branch, type Crumb, type Doc, type Match, type Properties, type Tag,
} from './model';
import { follow, More, type OpenPage } from './navigation';
import { createRequest, type Tree } from './resources';
import { compareField, operators, readFilters, sameFilters, storeQuery, takesValue, validQuery, type Filters } from './searchConditions';
import css from './tables.module.css';

type View = {tree:Tree;lines:Lines;online:boolean;open:OpenPage};
type RowProps = View & {node:Doc;path:Crumb[];saved?:(value:Doc)=>void};

function cacheTitle(tree:Tree,node:Doc) {
  tree.update(node.parent_id??'',page=>({...page,nodes:page.nodes.map(item=>item.id===node.id?node:item)}));
  tree.update(node.id,page=>({...page,parent:node}));
}

// Freeze the version that the user began editing. A refresh must not silently
// retarget a pending rename to a later version of the same node.
function TitleInput(props:RowProps & {heading?:boolean;focus?:()=>void;down?:()=>void;right?:()=>void}) {
  const [draft,setDraft]=createSignal<{source:Doc;value:string}>();
  const [issue,setIssue]=createSignal('');
  const [busy,setBusy]=createSignal(false);
  const controller=new AbortController();
  let field!:HTMLInputElement;
  let locked=false,skip=false;
  const canWrite=()=>allowed(props.node,'title',props.path) && !explicitBlank(props.node);
  onSettled(()=>()=>controller.abort());
  createEffect(()=>!!draft(),changed=>{
    if(!changed)return;
    const guard=props.lines.guard(()=>untrack(()=>!locked && (!draft() || window.confirm('編集中のタイトルを破棄して移動しますか？'))));
    const leave=(event:BeforeUnloadEvent)=>{if(locked || draft())event.preventDefault();};
    window.addEventListener('beforeunload',leave);
    return ()=>{guard();window.removeEventListener('beforeunload',leave);};
  });
  function cancel() {
    setDraft(undefined);setIssue('');field.value=props.node.title;
  }
  async function commit() {
    if(locked)return;
    const item=draft();
    if(!item || !item.value.trim() || item.value===item.source.title){cancel();return;}
    const reason=titleError(item.value,item.source.title);
    if(reason){setIssue(reason);return;}
    if(!props.online || !canWrite()){setIssue('現在は保存できません。入力内容を保持しています。');return;}
    const node=item.source;
    if(node.id!==props.node.id || node.updated_at!==props.node.updated_at){
      setIssue('別の編集がありました。');return;
    }
    locked=true;setBusy(true);setIssue('');
    try {
      const data=patchFor(node,{...draftFrom(node),title:item.value});
      const result=await saveNode({kind:'edit',node,data},controller.signal);
      if(controller.signal.aborted)return;
      if(result.title!==item.value || result.docs_library_id!==node.docs_library_id ||
        result.parent_id!==node.parent_id || !result.updated_at)throw new ApiError(409,'保存結果が一致しません。');
      const updated={...node,...result};
      cacheTitle(props.tree,updated);
      props.saved?.(updated);
      setDraft(undefined);
    } catch(error) {
      if(!controller.signal.aborted)setIssue(describe(error));
    } finally {
      locked=false;if(!controller.signal.aborted)setBusy(false);
    }
  }
  return <div class={css.titleInput} data-heading={props.heading?'yes':undefined}>
    <input ref={field} aria-label={props.heading?'ページタイトル':'Title '+props.node.title}
      data-docs-page-title={props.heading?'':undefined} autocomplete="off"
      value={draft()?.value??props.node.title} readonly={!canWrite() || busy() || !props.online}
      aria-busy={busy()?'true':'false'} aria-invalid={issue()?'true':'false'}
      onFocus={()=>props.focus?.()} onInput={e=>{
        if(!canWrite() || locked)return;
        const value=e.currentTarget.value;
        const source=draft()?.source??props.node;
        setDraft(value===source.title?undefined:{value,source});setIssue('');
      }}
      onBlur={()=>{if(skip){skip=false;return;}void commit();}}
      onKeyDown={e=>{
        if(e.isComposing || e.keyCode===229 || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey)return;
        if(e.key==='Escape' && !locked) {
          e.preventDefault();e.stopPropagation();cancel();
          if(!props.heading){skip=document.activeElement===field;field.blur();}
          return;
        }
        if(e.key==='ArrowRight' && props.right && field.selectionStart===field.value.length && field.selectionEnd===field.value.length) {
          e.preventDefault();props.right();return;
        }
        if(e.key!=='Enter' && !(e.key==='ArrowDown' && props.down))return;
        e.preventDefault();e.stopPropagation();
        if(e.repeat || locked)return;
        skip=document.activeElement===field;
        void commit();
        field.blur();
        props.down?.();
      }}/>
    <Show when={issue()}><span role="alert">{issue()}</span></Show>
  </div>;
}

export function PageHeading(props:RowProps & {edit:Edit;tag:(tag:Tag)=>void}) {
  const tags=createRequest<Properties>();
  let root!:HTMLDivElement;
  let requested=false;
  const [waiting,setWaiting]=createSignal(false);
  function fetchTags() {
    if(requested || !props.online)return;
    requested=true;
    const id=props.node.id;
    void tags.run(signal=>properties(id,signal));
  }
  function focusTitle() {
    const input=root.querySelector('input');
    input?.focus();input?.setSelectionRange(input.value.length,input.value.length);
  }
  const chips=()=>Array.from(root.querySelectorAll<HTMLButtonElement>('[data-docs-supertag-chip]'));
  const down=()=>props.lines.focus();
  function right() {
    fetchTags();
    if(chips().length)chips()[0]?.focus();
    else if(tags.state().loading)setWaiting(true);
  }
  createEffect(()=>waiting() && !tags.state().loading,ready=>{
    if(!ready)return;
    setWaiting(false);
    if(root.querySelector('input')===document.activeElement)chips()[0]?.focus();
  });
  return <div class={css.heading} ref={root} onPointerEnter={fetchTags}>
    <h2 aria-label={props.node.title}><TitleInput {...props} heading focus={fetchTags} down={down} right={right}/></h2>
    <For each={tags.state().value?.supertags}>{(tag,i)=>
      <button type="button" data-docs-supertag-chip="" class={css.chip} onClick={()=>props.tag(tag)}
        onKeyDown={e=>{
          if(e.isComposing || e.keyCode===229 || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey)return;
          if(e.key==='ArrowLeft' && i()>0)chips()[i()-1]?.focus();
          else if(e.key==='ArrowLeft' || e.key==='Escape')focusTitle();
          else if(e.key==='ArrowRight') {
            const next=chips()[i()+1];
            if(next)next.focus();else down();
          } else if((e.key==='Backspace'||e.key==='Delete') && allowed(props.node,'tag',props.path) && props.online) {
            if(!e.repeat)props.edit({type:'remove',node:props.node,tag});
          } else return;
          e.stopPropagation();e.preventDefault();
        }}>#{tag.name}</button>}
    </For>
  </div>;
}

function Jump(props:{node:Pick<Doc,'id'|'title'>;open:OpenPage}) {
  return <a class={css.jump} href={hashFor('docs',props.node.id)} aria-label={props.node.title+'を開く'}
    onClick={event=>follow(event,props.node.id,props.open)}>開く</a>;
}

export function ChildTable(props:View & {page:Branch;parent:Doc}) {
  const [title,setTitle]=createSignal('');
  const [adding,setAdding]=createSignal(false);
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  let name!:HTMLInputElement,locked=false;
  const controller=new AbortController();
  const canAdd=()=>allowed(props.parent,'child',props.page.ancestors);
  onSettled(()=>{
    const unregister=props.lines.guard(()=>untrack(()=>!locked && (!title() || window.confirm('追加中の行を破棄して移動しますか？'))));
    return ()=>{controller.abort();unregister();};
  });
  async function add() {
    if(locked || !canAdd() || !props.online)return;
    const issue=titleError(title());
    if(issue){setError(issue);return;}
    locked=true;setBusy(true);setError('');
    try {
      const data=newNode(crypto.randomUUID(),props.parent,{title:title(),description:'',kind:'paragraph',content:''});
      await save({kind:'create',data},controller.signal);
      if(controller.signal.aborted)return;
      setTitle('');setAdding(false);
      await props.tree.load(props.parent.id,'refresh');
    } catch(reason){if(!controller.signal.aborted)setError(describe(reason));}
    finally{locked=false;if(!controller.signal.aborted)setBusy(false);}
  }
  return <section class={css.view} aria-label="子ページのテーブル">
    <div class={css.line}>
      <span>{props.page.nodes.length}件{props.page.next_cursor?'以上':''}</span>
      <Show when={canAdd()}><button class="outline" disabled={!props.online || adding()} onClick={()=>{
        setAdding(true);onSettled(()=>name.focus());
      }}>＋ 行を追加</button></Show>
    </div>
    <Show when={adding()}>
      <form class={css.line} onSubmit={e=>{e.preventDefault();void add();}}>
        <input ref={name} aria-label="新しい行のタイトル" required disabled={busy()} value={title()} onInput={e=>setTitle(e.currentTarget.value)}
          onKeyDown={e=>{if(e.isComposing || e.keyCode===229)return;if(e.key==='Escape'){
            e.preventDefault();setAdding(false);setTitle('');setError('');
          }}}/>
        <button class="primary" type="submit" disabled={busy() || !title().trim()}>追加</button>
        <button type="button" disabled={busy()} onClick={()=>{setAdding(false);setTitle('');setError('');}}>取消</button>
      </form>
    </Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <table class={css.table}><thead><tr><th>タイトル</th><th>更新日時</th><th>ページ</th></tr></thead>
      <tbody><For each={props.page.nodes} keyed={node=>node.id}>{node=>
        <tr>
          <td><Show when={!explicitBlank(node())} fallback={<span class="muted">空行</span>}>
            <TitleInput {...props} node={node()} path={[...props.page.ancestors,props.parent]}/>
          </Show></td>
          <td><time>{formatTime(node().updated_at)}</time></td>
          <td><Jump node={node()} open={props.open}/></td>
        </tr>}
      </For></tbody>
    </table>
    <More tree={props.tree} parent={props.parent.id}/>
  </section>;
}

type Result={match:Match;details?:Properties};

function SearchTitle(props:View & {match:Match}) {
  const page=createRequest<Branch>();
  const [saved,setSaved]=createSignal<Doc>();
  let cell!:HTMLDivElement;
  // Search hits are only ID/title projections. Fetch the authorized branch
  // before allowing a rename or choosing a version for its conditional write.
  async function inspect(field:HTMLInputElement) {
    if(page.state().loading || !props.online)return;
    const id=props.match.id;
    await page.run(signal=>browse(id,null,signal));
    if(!cell.isConnected || (document.activeElement!==document.body && document.activeElement!==field))return;
    const input=cell.querySelector('input');
    if(input && input!==field){input.focus();input.select();}
  }
  return <div ref={cell}>
    <Show when={page.state().value?.parent} fallback={
      <input class={css.pending} aria-label={'Title '+props.match.title} value={props.match.title}
        readonly aria-busy={page.state().loading?'true':'false'} onFocus={e=>void inspect(e.currentTarget)}/>
    }>{node=>
      <TitleInput {...props} node={saved()??node()} path={page.state().value?.ancestors??[]} saved={setSaved}/>}
    </Show>
    <Show when={page.state().error}><span role="alert">{page.state().error}</span></Show>
  </div>;
}

function fieldText(row:Result,id:string) {
  const found=row.details?.field_values.find(item=>item.field_id===id && item.node_id===row.match.id);
  if(Array.isArray(found?.value_json))return found.value_json.join('、');
  return fieldInput(found);
}

export function SearchTable(props:View & {parent:Doc;tag?:Tag}) {
  const initial=createMemo(()=>props.tag?{...readFilters(null),tag:props.tag.id}:readFilters(props.parent.query_json));
  const canSave=()=>!props.tag && validQuery(props.parent.query_json) && allowed(props.parent,'query',
    props.tree.status(props.parent.id)?.page?.ancestors??[]);
  const [writing,setWriting]=createSignal(false);
  const [failure,setFailure]=createSignal('');
  const [confirmed,setConfirmed]=createSignal(false);
  const controller=new AbortController();
  let source=untrack(()=>props.parent);
  let pending:Filters|undefined;
  let saving=false;
  onSettled(()=>{
    const unregister=props.lines.guard(()=>untrack(()=>!saving && (!failure() || window.confirm('保存できなかった検索条件を破棄して移動しますか？'))));
    const leave=(e:BeforeUnloadEvent)=>{if(saving || failure())e.preventDefault();};
    window.addEventListener('beforeunload',leave);
    return ()=>{controller.abort();unregister();window.removeEventListener('beforeunload',leave);};
  });
  async function persist(q:Filters) {
    if(!canSave())return;
    pending=q;
    if(saving || sameFilters(q,readFilters(source.query_json)) && !failure())return;
    saving=true;setWriting(true);setConfirmed(false);setFailure('');
    try {
      while(pending && !controller.signal.aborted) {
        const next=pending;
        pending=undefined;
        if(!props.online || !canSave())throw new ApiError(403,'書き込み権限と接続状態を確認してください。');
        if(sameFilters(next,readFilters(source.query_json)))continue;
        const saved=await storeQuery(source,next,controller.signal);
        if(controller.signal.aborted)return;
        source=saved;
        cacheTitle(props.tree,saved);
        setConfirmed(true);
      }
    } catch(reason) {
      if(!controller.signal.aborted)setFailure(describe(reason));
    } finally {
      saving=false;
      if(!controller.signal.aborted)setWriting(false);
    }
  }
  const [text,setText]=createSignal(()=>initial().text);
  const [tag,setTag]=createSignal(()=>initial().tag);
  const [field,setField]=createSignal(()=>initial().field);
  const [op,setOp]=createSignal(()=>initial().op);
  const [value,setValue]=createSignal(()=>initial().value);
  const [filter,setFilter]=createSignal(()=>initial());
  const results=createRequest<Result[]>();
  // A saved tag condition (or a tag page) means the rows share that tag's typed
  // fields, so show them as columns from the start instead of behind a button.
  const [showFields,setShowFields]=createSignal(()=>!!initial().field || !!initial().tag);
  const [limit,setLimit]=createSignal(20);
  const fields=createMemo(()=>{
    const options=new Map<string,string>();
    for(const row of results.state().value??[])for(const definition of row.details?.fields??[])
      options.set(definition.id,definition.name);
    if(field() && !options.has(field()))options.set(field(),'指定された属性');
    return [...options];
  });
  const visible=createMemo(()=>{
    const query=filter();
    const entries=results.state().value??[];
    if(!query.field)return entries;
    return entries.filter(row=>compareField(fieldText(row,query.field),query));
  });
  async function find(q:ReturnType<typeof filter>,count:number,withFields:boolean) {
    const project=props.tag?null:props.parent.project_id;
    await results.run(async signal=>{
      const matches=await search(q.text,q.tag,project,count,signal);
      const rows:Result[]=matches.map(match=>({match}));
      if(withFields) {
        for(let start=0;start<rows.length;start+=4) {
          signal.throwIfAborted();
          await Promise.all(rows.slice(start,start+4).map(async row=>{
            row.details=await properties(row.match.id,signal);
          }));
        }
      }
      return rows;
    });
  }
  onSettled(()=>{void find(filter(),limit(),showFields());});
  function apply() {
    const old=filter();
    const q={text:text()===old.text?old.text:text().trim(),tag:tag(),field:field(),op:op(),value:value()};
    setFilter(q);
    if(!sameFilters(q,old))void persist(q);
    if(q.text!==old.text || q.tag!==old.tag || results.state().error){
      setLimit(20);void find(q,20,showFields());
    }
  }
  function keydown(e:KeyboardEvent) {
    if(e.isComposing || e.keyCode===229 || e.key!=='Enter')return;
    e.preventDefault();
    if(!e.repeat)apply();
  }
  return <section class={css.view} aria-label="検索結果テーブル">
    <div class={css.line}>
      <input type="search" aria-label="テキストフィルタ" placeholder="テキストで絞り込む…" value={text()}
        onInput={e=>setText(e.currentTarget.value)} onBlur={apply} onKeyDown={keydown}/>
      <Show when={!props.tag}>
        <ComboBox label="タグで絞り込む" value={tag()} placeholder="保存されたタグ"
          change={id=>{setTag(id);onSettled(apply);}}
          options={[{value:'',label:'すべてのタグ'}, ...(props.tree.status('')?.page?.supertags ?? [])
            .map(item=>({value:item.id,label:item.name}))]}/>
      </Show>
      <Show when={!showFields()}>
        <button class="outline" onClick={()=>{setShowFields(true);void find(filter(),limit(),true);}}>属性で絞り込む</button>
      </Show>
    </div>
    <Show when={showFields()}>
      <div class={css.line}>
        <ComboBox label="対象の属性" value={field()} change={id=>{setField(id);onSettled(apply);}}
          options={[{value:'',label:'すべての属性'}, ...fields().map(([value,label])=>({value,label}))]}/>
        <Choice label="比較方法" disabled={!field()} value={op()} placeholder="未対応の比較方法"
          onChange={key=>{setOp(key);onSettled(apply);}}
          options={Object.entries(operators).map(([value,label])=>({value,label}))}/>
        <input placeholder="値" aria-label="属性の値" value={value()} disabled={!field() || !takesValue(op())}
          onInput={e=>setValue(e.currentTarget.value)} onKeyDown={keydown} onBlur={apply}/>
        <Show when={field() || value()}><button onClick={()=>{setField('');setValue('');onSettled(apply);}}>解除</button></Show>
      </div>
    </Show>
    <Show when={filter().field && !Object.hasOwn(operators,filter().op)}>
      <p role="alert">この比較方法には対応していません。</p>
    </Show>
    <Show when={failure()} fallback={<Show when={writing() || confirmed()}>
      <small role="status">{writing()?'検索条件を保存中…':'検索条件を保存しました。'}</small>
    </Show>}>
      <p role="alert">{failure()}<button disabled={!props.online || !canSave()} onClick={()=>void persist(filter())}>保存を再試行</button></p>
    </Show>
    <Show when={results.state().loading}><p role="status">検索中…</p></Show>
    <Show when={results.state().error}><p role="alert">{results.state().error}<button onClick={apply}>再試行</button></p></Show>
    <Show when={results.state().value}>
      <div class={css.wrap}><table class={css.table}>
        <thead><tr><th>タイトル</th><th>タグ</th>
          <For each={fields()}>{([,name])=><th>{name}</th>}</For><th>ページ</th>
        </tr></thead>
        <tbody><For each={visible()} keyed={row=>row.match.id}>{row=>
          <tr><td><SearchTitle {...props} match={row().match}/></td><td>{row().match.tags?.join('、')}</td>
            <For each={fields()}>{([id])=><td>{fieldText(row(),id)}</td>}</For>
            <td><Jump node={row().match} open={props.open}/></td>
          </tr>}
        </For></tbody>
      </table></div>
      <Show when={!visible().length}><p class="muted">条件に合うページはありません。</p></Show>
      <Show when={results.state().value?.length===limit()}>
        <Show when={limit()<100} fallback={<small>上位100件です。</small>}>
          <button onClick={()=>{const next=limit()+20;setLimit(next);void find(filter(),next,showFields());}}>続きを表示</button>
        </Show>
      </Show>
    </Show>
  </section>;
}

export function Records(props:View & {parent:Doc;selected:Tag|undefined;choose:(tag:Tag)=>void}) {
  const [adding,setAdding]=createSignal(false);
  const [query,setQuery]=createSignal('');
  const [name,setName]=createSignal('');
  const [error,setError]=createSignal('');
  const [busy,setBusy]=createSignal(false);
  const root=()=>props.tree.status('')?.page;
  const controller=new AbortController();
  let input!:HTMLInputElement,locked=false;
  onSettled(()=>{
    const unregister=props.lines.guard(()=>untrack(()=>!locked && (!name().trim() || window.confirm('入力中のテーブル名を破棄して移動しますか？'))));
    return ()=>{unregister();controller.abort();};
  });
  async function create() {
    const title=name().trim();
    if(!title || locked || !props.online || !root()?.can_create_root)return;
    if(root()?.supertags?.some(item=>item.name===title)){setError('同じ名前のタグがあります。');return;}
    locked=true;setBusy(true);setError('');
    try {
      const data=await api<{ok:boolean;entity:Tag & {definition_role:string}}>('/api/docs/tag-definitions',{
        ...json('POST',{name:title,definition_role:'record_schema',base_type:'record',icon:'table-2'}),signal:controller.signal,
      });
      if(controller.signal.aborted)return;
      if(!data?.ok || !data.entity?.id || data.entity.name!==title || data.entity.definition_role!=='record_schema')
        throw new ApiError(502,'作成結果を確認できません。');
      props.tree.update('',page=>({...page,supertags:[...(page.supertags??[]),data.entity]}));
      setAdding(false);setName('');setQuery('');props.choose(data.entity);
    } catch(reason){if(!controller.signal.aborted)setError(describe(reason));}
    finally{locked=false;if(!controller.signal.aborted)setBusy(false);}
  }
  function cancel(){setAdding(false);setName('');setError('');}
  return <section class={css.view} aria-label="タグ・レコード設定">
    <div class={css.line}>
      <input type="search" aria-label="タグを検索" placeholder="タグを検索…" value={query()} onInput={e=>setQuery(e.currentTarget.value)}/>
      <Show when={root()?.can_create_root}>
        <button class="outline" disabled={adding() || !props.online}
          onClick={()=>{setAdding(true);onSettled(()=>input.focus());}}>＋ 新規テーブル</button>
      </Show>
    </div>
    <Show when={adding()}>
      <form class={css.line} onSubmit={e=>{e.preventDefault();void create();}}>
        <input ref={input} aria-label="テーブル名" placeholder="テーブル名" maxlength={120} required
          value={name()} disabled={busy()} onInput={e=>setName(e.currentTarget.value)}
          onKeyDown={e=>{if(e.isComposing || e.keyCode===229)return;if(e.key==='Escape'){e.preventDefault();cancel();}}}/>
        <button type="submit" class="primary" disabled={busy() || !name().trim()}>作成</button>
        <button type="button" disabled={busy()} onClick={cancel}>取消</button>
      </form>
    </Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <div class={css.tags}>
      <For each={root()?.supertags?.filter(item=>item.name.toLowerCase().includes(query().trim().toLowerCase()))}>{tag=>
        <button class={css.chip} aria-pressed={props.selected?.id===tag.id?'true':'false'} onClick={()=>props.choose(tag)}>#{tag.name}</button>}
      </For>
    </div>
    <Show when={props.selected} keyed>{tag=>
      <><strong>#{tag.name}</strong><SearchTable {...props} tag={tag}/></>}
    </Show>
  </section>;
}
