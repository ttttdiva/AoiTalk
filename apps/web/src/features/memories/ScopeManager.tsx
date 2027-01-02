import { createMemo,createSignal,For,onSettled,Show } from 'solid-js';
import { ComboBox } from '../../shell/ComboBox';
import { api,ApiError,json,message,type ScreenProps } from '../../platform';
import { createDraft,deleteDraft,DraftNotice } from '../../shell/draft';
import { dateTime,Read } from '../../shell/Read';

const scopes={user:'ユーザー',project:'プロジェクト',task:'タスク',session:'セッション'};
type Scope=keyof typeof scopes;
type Tab=Scope|'history';
const tabs={...scopes,history:'履歴'};
interface Memory {
  id:string; user_id:string; scope_type:Scope; scope_id:string; title?:string; content:string;
  version:number; is_pinned:boolean; status:string; updated_at?:string; memory_type:string;
  project_id?:string; task_id?:string; session_id?:string;
  structured_data?:{personal_fact?:unknown}; source_type?:string; trust_level?:string;
}
interface Receipt {success:boolean;memory_id:string;replaced_id?:string;memory:Memory}
function matchesOwner(row:Memory,owner:string|undefined) {
  if(!owner || !row || row.user_id!==owner || typeof row.scope_id!=='string' || !row.scope_id)return false;
  switch(row.scope_type) {
    case 'user': return row.scope_id===owner;
    case 'project': return row.scope_id===row.project_id;
    case 'task': return row.scope_id===row.task_id;
    case 'session': return row.scope_id===row.session_id;
    default: return false;
  }
}

export function ScopeManager(props:{screen:ScreenProps;back:()=>void}) {
  const [tab,setTab]=createSignal<Tab>('user');
  const [query,setQuery]=createSignal('');
  const [moving,setMoving]=createSignal<Memory>();
  const [scope,setScope]=createSignal<Scope>('user');
  const [target,setTarget]=createSignal('');
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const [notice,setNotice]=createSignal('');
  const [revision,bump]=createSignal(0);
  const moveDraft=createDraft<{memoryId:string;scope:Scope;target:string}>({
    key:()=>'memories:scope-move',
    actor:()=>props.screen.user?.id,
    storage:'memory',
    initial:()=>({memoryId:'',scope:'user',target:''}),
    isEmpty:v=>!v.memoryId || !v.target.trim(),
  });
  let disposed=false;
  onSettled(()=>()=>{disposed=true;});
  const locked=()=>!props.screen.online || busy();
  const targetId=()=>scope()==='user'?props.screen.user?.id:target().trim();
  const valid=(row:Memory)=>!!targetId() && (scope()!==row.scope_type || targetId()!==row.scope_id);
  function syncDraft(nextScope:Scope,nextTarget:string) {
    const row=moving();
    if (!row) return;
    moveDraft.set({memoryId:row.id,scope:nextScope,target:nextTarget});
  }
  function cancel() {moveDraft.clear();setMoving(undefined);setTarget('');setError('');}
  function leave() {
    setMoving(undefined);setTarget('');setError('');setNotice('');return true;
  }
  async function mutate(row:Memory,move:boolean) {
    if(locked() || row.status!=='active' || tab()==='history' || tab()!==row.scope_type ||
      !matchesOwner(row,props.screen.user?.id) || !Number.isSafeInteger(row.version) ||
      !row.id || row.id==='.' || row.id==='..')return;
    if(move && (moving()!==row || !valid(row) || row.structured_data?.personal_fact))return;
    const savedActor=props.screen.user?.id;
    const dest=scope(),id=targetId();
    const patch=move?{version:row.version,scope:dest,...(dest!=='user' && {scope_id:id,[dest+'_id']:id})}:
      {version:row.version,is_pinned:!row.is_pinned};
    setBusy(true);setError('');setNotice('');
    try {
      const reply=await api<Receipt>('/api/memories/'+encodeURIComponent(row.id)+(move?'/move-scope':''),
        json(move?'POST':'PATCH',patch));
      const saved=reply.memory;
      if(!reply.success || !saved || saved.id!==reply.memory_id || !matchesOwner(saved,savedActor) ||
        (reply.replaced_id!==row.id && saved.id!==row.id) ||
        (move ? saved.scope_type!==dest || saved.scope_id!==id :
          saved.scope_type!==row.scope_type || saved.scope_id!==row.scope_id || saved.is_pinned===row.is_pinned))
        throw new ApiError(502,'更新結果を確認できません。一覧を再取得してください。');
      if (move) deleteDraft('memory',savedActor,'memories:scope-move');
      if (disposed) return;
      cancel();setNotice(move?scopes[dest]+' に移動しました。':saved.is_pinned?'固定しました。':'固定を解除しました。');
      bump(n=>n+1);
    } catch(reason){if (!disposed) setError(message(reason));}
    finally {if (!disposed) setBusy(false);}
  }
  return <section class="scope-manager">
    <header>
      <button disabled={busy()} onClick={()=>{if(leave())props.back();}}>個人の記憶に戻る</button>
      <h1>範囲別の記憶・履歴</h1>

    </header>
    <div class="scopes" role="group" aria-label="記憶の範囲">
      <For each={Object.entries(tabs)}>{([key,label])=>
        <button aria-pressed={tab()===key?'true':'false'} disabled={busy()} onClick={()=>{if(leave())setTab(key as Tab);}}>{label}</button>}
      </For>
      <input type="search" aria-label="内容・種類で検索" placeholder="内容・種類で検索…" value={query()} disabled={!!moving() || busy()}
        onInput={e=>setQuery(e.currentTarget.value)}/>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={notice()}><p role="status">{notice()}</p></Show>
    <Show when={tab()} keyed>{active=>
      <Read<{success:boolean;memories:Memory[]}> path={'/api/memories?'+(active==='history'?'include_history=true':'scope='+active)+'&limit=1000'} reload={revision()}>
        {data=>{
          // A historical row can lose its session reference. Never search or render it.
          const validList=data?.success===true && Array.isArray(data.memories);
          const permitted=createMemo(()=>validList?data.memories.filter(row=>
            matchesOwner(row,props.screen.user?.id) && (active==='history' || row.scope_type===active)):[]);
          const rows=createMemo(()=>permitted().filter(row=>
            [row.title,row.content,row.memory_type].some(value=>value?.toLocaleLowerCase().includes(query().trim().toLocaleLowerCase()))));
          return <Show when={validList && (!data.memories.length || permitted().length)} fallback={<p role="alert">記憶の所有者と範囲を確認できません。再取得してください。</p>}>
            <p class="muted">{rows().length}件 {data.memories.length===1000?'（取得した1,000件を検索）':''}</p>
            <Show when={permitted().length<data.memories.length}>
              <small role="status">所有者または範囲を確認できない記録は表示していません。</small>
            </Show>
            <div class="scope-rows">
              <For each={rows()} fallback={<p class="muted">該当する記憶はありません。</p>}>{row=>
                <article>
                  <header>
                    <strong>{row.title || scopes[row.scope_type]}</strong>
                    <small>{scopes[row.scope_type]} · {row.memory_type} · 第{row.version}版 · {dateTime(row.updated_at)}</small>
                    <Show when={active==='history' || row.status!=='active'}><span>{row.status}</span></Show>
                    <Show when={active!=='history' && row.status==='active'}>
                      <button class="outline" aria-pressed={row.is_pinned?'true':'false'} disabled={locked() || !!moving()}
                        onClick={()=>void mutate(row,false)}>{row.is_pinned?'固定解除':'固定'}</button>
                      <Show when={!row.structured_data?.personal_fact}>
                        <button disabled={locked() || !!moving()} onClick={()=>{
                          const saved=moveDraft.value();
                          const resumed=saved.memoryId===row.id && !!saved.target.trim();
                          setScope(resumed?saved.scope:(row.scope_type==='user'?'project':'user'));
                          setTarget(resumed?saved.target:'');
                          setMoving(row);setError('');setNotice('');
                        }}>スコープを移動</button>
                      </Show>
                    </Show>
                  </header>
                  <p>{row.content}</p>
                  <small>{[row.source_type,row.trust_level,row.scope_type!=='user' && row.scope_id].filter(Boolean).join(' · ')}</small>
                  <Show when={moving()===row}>
                    <form onSubmit={e=>{e.preventDefault();void mutate(row,true);}}
                      onKeyDown={e=>{if(!busy() && !e.isComposing && e.key==='Escape')cancel();}}>
                      <DraftNotice resumed={moveDraft.resumed() && moveDraft.value().memoryId===row.id} disabled={busy()}
                        onDiscard={()=>{moveDraft.discard();setTarget('');setError('');}}/>
                      <label>移動先<select disabled={busy()} value={scope()} onChange={e=>{
                        const next=e.currentTarget.value as Scope;
                        setScope(next);setTarget('');syncDraft(next,'');
                      }}>
                        <For each={Object.entries(scopes).filter(([key])=>row.scope_type!=='user' || key!=='user')}>{([key,title])=>
                          <option selected={key===scope()} value={key}>{title}</option>}
                        </For>
                      </select></label>
                      <Show when={scope()==='project'}>
                        <Read<{projects:{id:string;name:string;is_participating?:boolean}[]}> path="/api/projects">{list=>
                          <ComboBox label="移動先のプロジェクト" value={target()} disabled={busy()}
                            placeholder="プロジェクトを選択" change={id=>{setTarget(id);syncDraft(scope(),id);}}
                            options={list.projects.filter(p=>p.is_participating!==false).map(p=>({value:p.id,label:p.name}))}/>}
                        </Read>
                      </Show>
                      <Show when={scope()==='task' || scope()==='session'}>
                        <input required aria-label={scopes[scope()]+'ID'} placeholder={scopes[scope()]+'ID'} value={target()}
                          disabled={busy()} onInput={e=>{setTarget(e.currentTarget.value);syncDraft(scope(),e.currentTarget.value);}}/>
                      </Show>
                      <button type="submit" class="primary" disabled={locked() || !valid(row)}>移動する</button>
                      <button type="button" disabled={busy()} onClick={cancel}>キャンセル</button>
                      <Show when={scope()!=='user'}><small>移動すると、移動先の権限に応じて他の利用者にも共有されます。</small></Show>
                    </form>
                  </Show>
                </article>}
              </For>
            </div>
          </Show>;
        }}
      </Read>}
    </Show>
  </section>;
}
