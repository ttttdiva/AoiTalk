import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { Icon } from '../../Icon';
import { api, ApiError, json, message } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { dateTime } from '../../shell/Read';
import { field, ref, required, type Owner } from './Owner';
import s from './personal.module.css';
import css from './facts.module.css';

type Fact = {category:string; field:string; value:string; observed_on?:string};
type RecordRow = {
  id:string; dedupe_key:string; user_id:string; scope_type:string; scope_id:string; memory_type:string;
  version:number; status:string; created_at?:string; updated_at:string; structured_data:{personal_fact:Fact};
  source_type:string; evidence_refs?:{type?:string}[]; evidence_span?:{personal_fact_quote?:string};
};
type Page = {success:boolean; memories:RecordRow[]; has_more:boolean};
type Receipt = {success:boolean; memory_id:string; memory:RecordRow; operation?:string};
const path = '/api/memories';
const size = 100;
const list = path+'?scope=user&personal_facts_only=true&limit='+size;
const states:Record<string,string> = {active:'現在',superseded:'変更前',forgotten:'忘却済み',candidate:'候補',expired:'期限切れ'};
const fact = (row:RecordRow) => row.structured_data.personal_fact;
const source = (row:RecordRow) => row.evidence_refs?.some(e=>e.type==='manual_update') ? '本人が編集' :
  row.source_type === 'manual' ? '本人入力' : '会話から記録';
function valid(row:RecordRow, owner:string) {
  const item=row?.structured_data?.personal_fact;
  return !!owner && row?.user_id===owner && row.scope_id===owner && row.scope_type==='user' &&
    row.memory_type==='fact' && row.dedupe_key?.startsWith('personal-fact:') && Number.isSafeInteger(row.version) && row.version>0 && typeof row.id==='string' && !!row.id &&
    !!item && [item.category,item.field,item.value].every(value=>typeof value==='string' && !!value.trim()) &&
    (!item.observed_on || typeof item.observed_on==='string');
}

const FACT_DRAFT_KEY = 'personal:facts:edit';
type FactDraft = { mode: 'new' | 'edit'; rowId: string; category: string; field: string; value: string; observed_on: string };

export function Facts(props:Owner) {
  const owner=untrack(()=>props.ctx.user!.id);
  const editDraft=createDraft<FactDraft>({
    key:()=>FACT_DRAFT_KEY,
    actor:()=>owner,
    storage:'memory',
    initial:()=>({mode:'new',rowId:'',category:'',field:'',value:'',observed_on:''}),
    isEmpty:v=>!v.category && !v.field && !v.value && !v.observed_on,
  });
  const [rows,setRows]=createSignal<RecordRow[]>([]);
  const [query,setQuery]=createSignal('');
  const [history,setHistory]=createSignal(false);
  const [offset,setOffset]=createSignal(0);
  const [more,setMore]=createSignal(false);
  const [loading,setLoading]=createSignal(true);
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const [notice,setNotice]=createSignal('');
  const [edit,setEdit]=createSignal<{row?:RecordRow} | undefined>(
    untrack(()=>editDraft.resumed() && editDraft.value().mode==='new' ? {} : undefined),
  );
  const [failure,setFailure]=createSignal('');
  const [conflict,setConflict]=createSignal(false);
  const [latest,setLatest]=createSignal<RecordRow>();
  const [revision,bump]=createSignal(0);
  let disposed=false;
  let opener:string|undefined;
  let press:{x:number;y:number;dragged:boolean}|undefined;
  function trackDrag(event:MouseEvent) {
    if (press && Math.hypot(event.clientX-press.x,event.clientY-press.y)>5) press.dragged=true;
  }
  let add!:HTMLButtonElement;
  let pending:{body:string;key:string}|undefined;
  const current=()=>!disposed && props.ctx.user?.id===owner && props.ctx.capabilities?.profile==='personal';
  const disabled=()=>loading() || busy() || !!edit();
  const filtered=createMemo(()=>{
    const key=query().normalize('NFKC').trim().toLocaleLowerCase();
    return rows().filter(row=>{
      const item=fact(row);
      return !key || [item.category,item.field,item.value].join(' ').normalize('NFKC').toLocaleLowerCase().includes(key);
    });
  });
  const groups=createMemo(()=>{
    const result=new Map<string,RecordRow[]>();
    for (const row of filtered()) {
      const key=history() ? '基本情報の履歴' : fact(row).category;
      if (!result.has(key)) result.set(key,[]);
      result.get(key)!.push(row);
    }
    return Array.from(result.entries());
  });

  onSettled(()=>()=>{disposed=true;});
  createEffect(()=>({at:offset(),past:history(),revision:revision()}),({at,past})=>{
    const controller=new AbortController();
    const url=list+'&offset='+at+(past?'&include_history=true':'');
    setLoading(true);setError('');setRows([]);setMore(false);
    api<Page>(url,{signal:controller.signal,cache:'no-store'}).then(page=>{
      if (!current() || controller.signal.aborted) return;
      if (page?.success!==true || !Array.isArray(page.memories) || typeof page.has_more!=='boolean' ||
          page.memories.length>size || (page.has_more && page.memories.length!==size) ||
          !page.memories.every(row=>valid(row,owner) && (past || row.status==='active')))
        throw new ApiError(502,'本人の基本情報を確認できません。サーバーの対応状況を確認してください。');
      setRows(page.memories);setMore(page.has_more);
      if (!past && !untrack(edit) && untrack(editDraft.resumed)) {
        const saved=untrack(editDraft.value);
        if (saved.mode==='edit' && saved.rowId) {
          const hit=page.memories.find(row=>row.id===saved.rowId);
          if (hit) setEdit({row:hit});
        }
      }
    }).catch(reason=>{
      if (current() && !controller.signal.aborted) setError(message(reason));
    }).finally(()=>{
      if (current() && !controller.signal.aborted) setLoading(false);
    });
    return ()=>controller.abort();
  });

  function draftFields(row?:RecordRow):FactDraft {
    const cur=editDraft.value();
    if (row) {
      if (editDraft.dirty() && cur.mode==='edit' && cur.rowId===row.id) return cur;
      const item=fact(row);
      return {mode:'edit',rowId:row.id,category:item.category,field:item.field,value:item.value,observed_on:item.observed_on ?? ''};
    }
    if (editDraft.dirty() && cur.mode==='new') return cur;
    return {mode:'new',rowId:'',category:'',field:'',value:'',observed_on:''};
  }
  function patchDraft(row:RecordRow|undefined, patch:Partial<FactDraft>) {
    const base=draftFields(row);
    editDraft.set({...base,...patch});
  }
  function refresh() { setNotice('');bump(n=>n+1); }
  function start(target:HTMLElement,row?:RecordRow) {
    if (disabled()) return;
    const cur=editDraft.value();
    const matches=row ? (editDraft.dirty() && cur.mode==='edit' && cur.rowId===row.id)
      : (editDraft.dirty() && cur.mode==='new');
    if (!matches) editDraft.clear();
    opener=target.id;pending=undefined;setLatest(undefined);
    setEdit(row ? {row} : {});setFailure('');setNotice('');setConflict(false);
    onSettled(()=>document.getElementById(row ? 'fact-value' : 'fact-category')?.focus());
  }
  function close(reload=false) {
    editDraft.clear();pending=undefined;setEdit(undefined);
    if (reload) refresh();
    onSettled(()=> (document.getElementById(opener || '') ?? add)?.focus());
  }
  // Keep the draft mounted while showing the current server value. Never retry a stale PATCH automatically.
  async function compare(row:RecordRow) {
    setLatest(undefined);
    const page=await api<Page>(list+'&offset=0',{cache:'no-store'}).catch(()=>undefined);
    if (!current() || !page?.success || !Array.isArray(page.memories) || !row.dedupe_key) return;
    setLatest(page.memories.find(candidate=>valid(candidate,owner) && candidate.status==='active' &&
      candidate.dedupe_key===row.dedupe_key && candidate.version>row.version));
  }
  async function save(form:HTMLFormElement,row?:RecordRow) {
    if (busy() || !current() || !props.ctx.online) return;
    setBusy(true);setFailure('');setConflict(false);
    try {
      const fields=new FormData(form);
      const existing=row && fact(row);
      const date=field(fields,'observed_on');
      const item:Fact={category:existing?.category ?? required(fields,'category'),field:existing?.field ?? required(fields,'field'),
        value:required(fields,'value'),...(date && {observed_on:date})};
      if (existing && existing.value===item.value && existing.observed_on===item.observed_on)
        throw new ApiError(400,'変更する値または確認日を入力してください。');
      const structured_data={personal_fact:item};
      const body=JSON.stringify(item);
      if (pending?.body!==body) pending={body,key:crypto.randomUUID()};
      const request=row ? json('PATCH',{version:row.version,structured_data}) :
        json('POST',{scope:'user',memory_type:'fact',create_only:true,structured_data,idempotency_key:pending.key});
      const result=await api<Receipt>(row ? path+'/'+ref(row.id) : path,{
        ...request,headers:{...request.headers,'X-AoiTalk-Memory-Owner':owner},
      });
      const saved=result?.memory;
      if (!result?.success || !valid(saved,owner) || saved.status!=='active' || saved.id!==result.memory_id ||
          (row && (saved.version!==row.version+1 || saved.id===row.id || saved.dedupe_key!==row.dedupe_key)) || fact(saved).category!==item.category || fact(saved).field!==item.field ||
          fact(saved).value!==item.value || fact(saved).observed_on!==item.observed_on)
        throw new ApiError(502,'保存結果を確認できません。最新の情報を再取得してください。');
      deleteDraft('memory',owner,FACT_DRAFT_KEY);
      if (!current()) return;
      editDraft.clear();pending=undefined;setEdit(undefined);setQuery('');setOffset(0);
      setNotice(item.field+'を保存しました。');bump(n=>n+1);
    } catch (reason) {
      if (!current()) return;
      if (reason instanceof ApiError && reason.status===409) {
        setConflict(true);
        if (row) await compare(row);
        if (!current()) return;
        setFailure(latest() ? '保存前に内容が変わりました。最新版と入力内容を確認してください。' : row ? '別の変更が保存されています。入力内容を控えてから、最新版を確認してください。' :
          '同じ分類にこの項目があります。登録済みの項目を編集してください。');
      } else setFailure(message(reason));
    } finally { if(current()) setBusy(false); }
  }
  async function forget(row:RecordRow) {
    if (!current() || busy() || !props.ctx.online ||
        !window.confirm('「'+fact(row).field+'」を忘れますか？ 今後の会話には使われません。履歴は残ります。')) return;
    setBusy(true);setFailure('');
    try {
      const result=await api<Receipt>(path+'/'+ref(row.id)+'?version='+row.version,{method:'DELETE'});
      if (result?.operation!=='forgotten' || result.memory_id!==row.id)
        throw new ApiError(502,'忘却の結果を確認できません。再取得してください。');
      deleteDraft('memory',owner,FACT_DRAFT_KEY);
      if (!current()) return;
      editDraft.clear();setEdit(undefined);setOffset(0);setNotice('今後の会話に使わないようにしました。');bump(n=>n+1);
    } catch(reason) {
      if(current()) {
        setConflict(reason instanceof ApiError && reason.status===409);
        setFailure(conflict() ? '別の変更が保存されています。最新版を確認してください。' : message(reason));
      }
    } finally { if(current()) setBusy(false); }
  }
  function editor(row?:RecordRow) {
    const initial=row && fact(row);
    const values=()=>draftFields(row);
    return <form class={css.editor} onSubmit={e=>{e.preventDefault();if(!latest()) void save(e.currentTarget,row);}}
      onKeyDown={e=>{
        if(e.key==='Escape' && !e.isComposing && e.keyCode!==229 && !e.defaultPrevented) {
          e.preventDefault();e.stopPropagation();close();
        }
      }}>
      <fieldset disabled={busy()}>
        <legend>{initial ? initial.field+'を編集' : '基本情報を追加'}</legend>
        <DraftNotice resumed={editDraft.resumed()} disabled={busy()} onDiscard={()=>close()} />
        <div class={css.inputs}>
          <Show when={!row}>
            <label>分類<input id="fact-category" name="category" required maxlength={48} autocomplete="off" placeholder="例　好み"
              value={values().category} onInput={e=>patchDraft(row,{category:e.currentTarget.value})}/></label>
            <label>項目名<input name="field" required maxlength={80} autocomplete="off" placeholder="例　好きな色"
              value={values().field} onInput={e=>patchDraft(row,{field:e.currentTarget.value})}/></label>
          </Show>
          <label class={css.value}>内容<input id="fact-value" name="value" required maxlength={500} autocomplete="off"
            value={values().value} onInput={e=>patchDraft(row,{value:e.currentTarget.value})} placeholder="例　藍色"/></label>
          <label>確認日{!initial?.observed_on && !latest()?.structured_data.personal_fact.observed_on && '（任意）'}<SingleDateField label="確認日" name="observed_on" required={!!initial?.observed_on || !!latest()?.structured_data.personal_fact.observed_on}
            min={latest()?.structured_data.personal_fact.observed_on ?? initial?.observed_on} value={values().observed_on} onChange={v=>patchDraft(row,{observed_on:v})}/></label>
        </div>
        <Show when={failure()}><p role="alert">{failure()}</p></Show>
        <Show when={latest()}>{fresh=>
          <p>第{fresh().version}版（{source(fresh())}）　{fact(fresh()).value}　{fact(fresh()).observed_on}</p>
        }</Show>
        <div class={s.row}>
          <Show when={latest()} fallback={
            <button class="primary" type="submit" disabled={!props.ctx.online || busy()}>{busy()?'処理中…':'保存'}</button>
          }>{fresh=>
            <button class="primary" type="button" disabled={!props.ctx.online || busy()}
              onClick={e=>{const form=e.currentTarget.form;if(form?.reportValidity()) void save(form,fresh());}}>入力内容を最新版に反映</button>
          }</Show>
          <button type="button" onClick={()=>close()}>キャンセル</button>
          <Show when={conflict()}>
            <button type="button" class="outline" onClick={()=>close(true)}>入力を破棄して再取得</button>
          </Show>
          <Show when={row}><button type="button" disabled={!props.ctx.online || busy() || conflict() || !!latest()} class={css.forget}
            onClick={()=>void forget(row!)}>この項目を忘れる</button></Show>
        </div>
      </fieldset>
    </form>;
  }
  return <>
    <div class={s.bar}>
      <div>
        <h2>基本情報</h2>
      </div>
      <div class={s.row}>
        <RefreshOnReturn blocked={disabled()} run={refresh}/>
        <button class="outline" disabled={disabled()} aria-pressed={history()?'true':'false'}
          onClick={()=>{setOffset(0);setNotice('');setHistory(v=>!v);}}>
          <Icon name="time"/>{history()?'現在の情報に戻る':'変更履歴'}</button>
        <Show when={!history()}>
          <button ref={add} class="primary" disabled={disabled() || !props.ctx.online || !!error()} onClick={e=>start(e.currentTarget)}>
            <Icon name="add"/>項目を追加</button>
        </Show>
      </div>
    </div>
    <Show when={notice()}><p role="status">{notice()}</p></Show>
    <Show when={loading()}><p class={s.small} role="status">読み込み中…</p></Show>
    <Show when={error()}><div class={s.row}><p role="alert">{error()}</p><button class="outline" onClick={refresh}>再試行</button></div></Show>
    <Show when={edit() && !edit()?.row}>{editor()}</Show>
    <Show when={!loading() && !error()}>
      <Show when={rows().length || offset()}>
        <div class={s.row}>
          <input class={css.search} type="search" name="search" autocomplete="off" aria-label="表示中の基本情報を検索"
            placeholder="分類・項目名・内容で検索…" value={query()} disabled={!!edit()} onInput={e=>setQuery(e.currentTarget.value)}/>
          <span class={s.small} aria-live="polite">表示中の{rows().length}件{query() && 'のうち '+filtered().length+'件'}</span>
        </div>
      </Show>
      <For each={groups()} fallback={<Show when={!edit()}>
        <p class={s.empty}>{query()?'表示中の項目に一致する情報はありません。':history()?'履歴はありません。':
          '登録済みの項目はありません。'}</p>
      </Show>}>{([category,items]) =>
        <section class={css.group}>
          <h3>{category}</h3>
          <For each={items}>{row=>
            <Show when={edit()?.row===row} fallback={
              <Show when={history()} fallback={
                <button type="button" id={'fact-'+row.id} class={css.line} disabled={!!edit()} aria-label={fact(row).field+'を編集'}
                  onPointerDown={e=>{press={x:e.clientX,y:e.clientY,dragged:false};}}
                  onPointerMove={trackDrag}
                  onPointerCancel={()=>{press=undefined;}}
                  onClick={e=>{
                    trackDrag(e);
                    const dragged=e.detail>0 && press?.dragged;
                    press=undefined;
                    if(!dragged && !e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey) start(e.currentTarget,row);
                  }}>
                  <strong>{fact(row).field}</strong>
                  <span>{fact(row).value}</span>
                  <span class={s.small}>{fact(row).observed_on && '確認日 '+fact(row).observed_on+'　'}{source(row)}</span>
                  <Icon name="edit"/>
                </button>
              }>
                <article class={css.history}>
                  <div class={s.row}>
                    <strong>{fact(row).category} / {fact(row).field}</strong>
                    <span class={s.badge}>{states[row.status] ?? row.status}</span>
                    <span class={s.small}>第{row.version}版　{source(row)}　{dateTime(row.created_at ?? row.updated_at)}</span>
                  </div>
                  <p>{fact(row).value} <Show when={fact(row).observed_on}><small>（確認日 {fact(row).observed_on}）</small></Show></p>
                  <Show when={row.evidence_span?.personal_fact_quote}>{quote=>
                    <details><summary>根拠の発言</summary><pre>{quote()}</pre></details>
                  }</Show>
                </article>
              </Show>
            }>{editor(row)}</Show>
          }</For>
        </section>
      }</For>
      <Show when={more() || offset()}>
        <div class={s.row}>
          <button class="outline" disabled={disabled() || !offset()} onClick={()=>setOffset(n=>n-size)}>前へ</button>
          <span>{offset()/size+1}ページ</span>
          <button class="outline" disabled={disabled() || !more()} onClick={()=>setOffset(n=>n+size)}>次へ</button>
        </div>
      </Show>
    </Show>
  </>;
}
