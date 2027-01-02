import { Choice } from '../../Choice';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, json, message } from '../../platform';
import { ComposerDialog } from './ComposerActions';
import { historyPath, segment } from './conversation';
import style from './chat.module.css';

type Response = components['schemas']['MediaUnifiedSearchResponse'];
type Hit = components['schemas']['MediaUnifiedHit'];
type Attachment = components['schemas']['ChatSearchAttachment'];
type Evidence = components['schemas']['MediaEvidenceResponse'];
type ConversationHit = components['schemas']['ConversationSearchResult'];
const labels = {docs:'Docs',knowledge:'Knowledge',conversation:'会話',media:'画像・音声・資料',files:'ファイル'};
type Lane = keyof typeof labels;
const base = '/api/search/media';
type Scope = 'project'|'current_context'|'space'|'all_readable';

export function ConversationSearch(props:{session:string;project:string|undefined;source:string|undefined;
  anchor?:() => HTMLElement|undefined;
  open:(session:string,id?:string)=>void;close:()=>void}) {
  const [query,setQuery] = createSignal('');
  const [media,setMedia] = createSignal(false);
  const [projectOnly,setProjectOnly] = createSignal(false);
  const [status,setStatus] = createSignal('all');
  const [results,setResults] = createSignal<ConversationHit[]>([]);
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const [index,setIndex] = createSignal(0);
  const visible = createMemo(() => results().filter(row => status() === 'all' || row.history_status === status()));
  let field!: HTMLInputElement;
  onSettled(() => {
    field.focus();
    try {
      const saved = localStorage.getItem('aoitalk-chat-history-status') || '';
      if (['ready','needs_attention','working'].includes(saved)) setStatus(saved);
    } catch { /* Private mode. */ }
  });
  createEffect(() => ({q:query().trim(),project:projectOnly() ? props.project : undefined,media:media()}),key => {
    setResults([]);setIndex(0);setError('');setBusy(false);
    if (!key.q || key.media) return;
    const controller = new AbortController();
    setBusy(true);
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams({q:key.q,limit:'50'});
      if (key.project) params.set('project_id',key.project);
      void api<{results:ConversationHit[]}>(historyPath+'/search?'+params,{signal:controller.signal}).then(data => {
        if (!controller.signal.aborted) setResults(data.results.filter(item => !!item.session_id));
      }).catch(reason => { if (!controller.signal.aborted) setError(message(reason)); })
        .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    },220);
    return () => {clearTimeout(timer);controller.abort();};
  });
  function open(row:ConversationHit) { props.open(row.session_id,row.message_id ?? undefined); }
  function move(step:number) {
    if (!visible().length) return;
    const next = (index() + step + visible().length) % visible().length;
    setIndex(next);
    document.getElementById('chat-hit-'+next)?.scrollIntoView?.({block:'nearest'});
  }
  return <ComposerDialog anchor={() => props.anchor?.()} title="会話・資料検索" close={props.close}>
    <div class={style.filters}>
      <button aria-pressed={media()?'false':'true'} onClick={() => { setMedia(false); field.focus(); }}>会話</button>
      <button aria-pressed={media()?'true':'false'} onClick={() => { setMedia(true); field.focus(); }}>添付・統合検索</button>
      <Show when={!media()}>
        <span class={style.searchNav}>
          <button type="button" aria-label="前の結果" title="前の結果" disabled={!visible().length} onClick={() => move(-1)}>↑</button>
          <button type="button" aria-label="次の結果" title="次の結果" disabled={!visible().length} onClick={() => move(1)}>↓</button>
        </span>
      </Show>
    </div>
    <input type="search" ref={field} data-first data-chat-search-input aria-label="会話・資料の検索語" placeholder="検索語を入力…" autocomplete="off"
      value={query()} onInput={e => setQuery(e.currentTarget.value)} onKeyDown={e => {
        if (media() || e.isComposing || e.keyCode === 229 || !visible().length) return;
        if (e.key === 'Enter') {
          e.preventDefault();
          // Enterは選択中の結果へ移動（ジャンプ）し、Shift+Enterは前の結果へ選択を戻す。
          if (e.shiftKey) move(-1);
          else { const row=visible()[index()]; if (row) open(row); }
        }
        else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          move(e.key === 'ArrowUp' ? -1 : 1);
        }
      }}/>
    <Show when={media()} fallback={<>
      <Show when={props.project}>
        <label><input type="checkbox" checked={projectOnly()} onChange={e => setProjectOnly(e.currentTarget.checked)}/>このプロジェクトのみ</label>
      </Show>
      <Choice label="検索結果の会話状態" value={status()} onChange={value => {setStatus(value);setIndex(0);}}
        options={[{value:'all',label:'すべて'},{value:'working',label:'処理中',icon:'reload'},
          {value:'ready',label:'準備完了',color:'var(--primary)'},{value:'needs_attention',label:'要確認',color:'var(--destructive)'}]}/>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Show when={query().trim() && !error()}><p role="status">{busy()?'検索中…':visible().length ? `${visible().length}件` : '一致する会話はありません。'}</p></Show>
      <div class={style.commands}>
        <For each={visible()}>{(row,at) =>
          <button id={'chat-hit-'+at()} aria-current={index() === at() ? 'true':undefined} onClick={() => open(row)}>
            <span>{row.title || row.character_name}<small>{row.snippet}</small></span>
          </button>}
        </For>
      </div>
    </>}>
      <MediaLookup query={query().trim()} project={props.project} session={props.session} source={props.source}/>
    </Show>
  </ComposerDialog>;
}

function MediaLookup(props:{session:string;project:string|undefined;source:string|undefined;query:string}) {
  const [scope,setScope] = createSignal<Scope>('all_readable');
  const [space,setSpace] = createSignal('');
  const [mode,setMode] = createSignal('combined');
  const [targets,setTargets] = createSignal(Object.keys(labels) as Lane[]);
  const [attachments,setAttachments] = createSignal<Attachment[]>([]);
  const [indices,setIndices] = createSignal<number[]>([]);
  const [result,setResult] = createSignal<Response>();
  const [detail,setDetail] = createSignal<Evidence>();
  const [error,setError] = createSignal('');
  const [readError,setReadError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const [attempt,retry] = createSignal(0);
  let read:AbortController|undefined;
  let search:AbortController|undefined;
  createEffect(() => props.project,id => {
    setSpace('');
    if (!id) return;
    const controller = new AbortController();
    void api<{id:string;space_id?:string}>('/api/projects/'+segment(id),{signal:controller.signal}).then(row => {
      if (row.id===id && row.space_id && !controller.signal.aborted) setSpace(row.space_id);
    }).catch(() => {});
    return () => controller.abort();
  });
  createEffect(() => ({id:props.session,message:props.source}),key => {
    setAttachments([]);setIndices([]);setReadError('');
    if (!key.id || !key.message) return;
    const controller = new AbortController();
    const params = new URLSearchParams({session_id:key.id,message_id:key.message});
    void api<Attachment[]>(base+'/attachments?'+params,{signal:controller.signal}).then(rows => {
      if (!controller.signal.aborted) setAttachments(rows);
    }).catch(reason => { if (!controller.signal.aborted) setReadError(message(reason)); });
    return () => controller.abort();
  });
  createEffect(() => ({q:props.query,session:props.session,source:props.source,project:props.project,
    scope:scope(),mode:mode(),targets:targets(),indices:indices(),retry:attempt(),space:scope()==='space'?space():''}),key => {
    setBusy(false);setResult(undefined);setDetail(undefined);setError('');read?.abort();
    if ((!key.q && !key.indices.length) || !key.targets.length) return;
    const controller = search = new AbortController();
    const signal = controller.signal;
    setBusy(true);
    const timer = window.setTimeout(() => {
      if (signal.aborted) return;
      const plan = {version:1,instruction:key.q,sources:[],mode:key.mode,scope:key.scope,targets:key.targets,limit:20};
      void api<Response>(base,{...json('POST',{plan,project_id:key.project ?? null,space_id:key.space || null,
        session_id:key.session || null,message_id:key.source ?? null,use_current_attachments:!!key.indices.length,
        attachment_indices:key.indices.length?key.indices:null,query:'',image:null,limit:20}),signal}).then(data => {
        if (!signal.aborted) setResult(data);
      }).catch(reason => { if (!signal.aborted) setError(message(reason)); })
        .finally(() => { if (!signal.aborted) setBusy(false); });
    },240);
    return () => {clearTimeout(timer); controller.abort(); read?.abort();};
  });
  async function verify(hit:Hit) {
    read?.abort();
    const controller = read = new AbortController();
    const signal = controller.signal;
    setDetail(undefined);setError('');
    try {
      const project_id = scope()==='project' || scope()==='current_context' ? props.project : undefined;
      const space_id = scope()==='space' ? space() : undefined;
      if (hit.target_kind==='media' || hit.target_kind==='files') {
        if (!hit.unit_id) throw new ApiError(422,'資料の参照を確認できません。');
        const params = new URLSearchParams();
        if (project_id) params.set('project_id',project_id);
        if (space_id) params.set('space_id',space_id);
        const {result} = await api<{result:{text:string}}>(base+'/'+segment(hit.unit_id)+(params.size?'?'+params:''),{signal});
        if (!signal.aborted) setDetail({text:result.text,citation:hit.citation??{},complete:false,warnings:['evidence_snippet']});
      } else {
        const response = await api<Evidence>(base+'/evidence',{...json('POST',{
          target_kind:hit.target_kind,locator:hit.locator,citation:hit.citation??{},project_id,space_id}),signal});
        if (!signal.aborted) setDetail(response);
      }
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401,403].includes(reason.status)) setResult(undefined);
      setError(message(reason));
    }
  }
  onSettled(() => () => read?.abort());
  return <>
    <div class={style.filters}>
      <Choice label="検索範囲" value={scope()} onChange={value=>setScope(value as Scope)} options={[
        {value:'all_readable',label:'閲覧可能なすべて',icon:'search'},
        {value:'current_context',label:'現在の会話',icon:'conversations',disabled:!props.session},
        {value:'project',label:'プロジェクト',icon:'projects',disabled:!props.project},
        {value:'space',label:'スペース',icon:'apps',disabled:!space()},
      ]}/>
      <Choice label="照合方法" value={mode()} onChange={value=>setMode(value)}
        options={[{value:'combined',label:'まとめて照合'},{value:'separate',label:'個別に照合'}]}/>
    </div>
    <div class={style.turnFlags}>
      <For each={Object.keys(labels) as Lane[]}>{lane =>
        <label><input type="checkbox" checked={targets().includes(lane)}
          onChange={e => setTargets(e.currentTarget.checked ? [...targets(),lane] : targets().filter(t => t!==lane))}/>
          {labels[lane]}</label>}
      </For>
    </div>
    <Show when={readError()}><p role="alert">{readError()}</p></Show>
    <For each={attachments()}>{file =>
      <label><input type="checkbox" checked={indices().includes(file.index)} onChange={e =>
        setIndices(e.currentTarget.checked?[...indices(),file.index]:indices().filter(i=>i!==file.index))}/>
        {file.filename} ・ {file.kind}</label>}
    </For>
    <Show when={busy()}><button onClick={() => {search?.abort();setBusy(false);}}>検索を取り消す</button></Show>
    <Show when={error()}><p role="alert">{error()}<button onClick={() => retry(v=>v+1)}>再試行</button></p></Show>
    <Show when={result()}>{data => <>
      <p role="status">{data().results.length}件{!data().complete?' ・ 一部のみ検索':''}{data().weak_match?' ・ 関連性が低い候補':''}</p>
      <Show when={detail()}>{row => <p>{row().text}{row().complete?'':'（抜粋）'}</p>}</Show>
      <div class={style.commands}>
        <For each={data().results}>{hit =>
          <button onClick={() => void verify(hit)}><span>{hit.title}<small>{hit.text}</small></span></button>}
        </For>
      </div>
    </>}</Show>
  </>;
}
