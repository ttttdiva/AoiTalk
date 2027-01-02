import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { api, ApiError } from '../../platform';
import type { components } from '../../openapi';
import { path, segment, type ChatMessage } from './conversation';
import type { Generation } from './live';
import type { Sent } from './Timeline';
import style from './chat.module.css';
import { MemoryGraph, referenceKey, referenceKeyDown, scopeLabel, scoreLabel, type Reference } from './MemoryGraph';
import css from './MemoryGraph.module.css';

type Projection = components['schemas']['MemorySelectionResponse'];
const stages = {scope_selection:'範囲の選択', relevance_decision:'関連性の判定', context_budget:'分量の調整'};
const activity = {running:'実行中',completed:'完了',disabled:'無効',skipped:'省略',blocked:'制限',failed:'失敗',cancelled:'中止'};
// Selection steps report internal engine ids; show what did the work instead.
const engines:Record<string,string> = {
  host:'アプリの規則', eg2:'埋め込み検索', 'gemini-decision-2':'Geminiで判定', jev:'Jevで判定',
  'd1-2b':'端末内モデルで判定', 'torchcast-decision-4b-v1.3':'端末内モデルで判定',
};
/** Each stage reports when it starts and again when it ends; only the latest report matters. */
const latestSteps = <T extends {stage:string}>(history:readonly T[] | undefined) =>
  [...new Map((history ?? []).map(step => [step.stage,step])).values()];
const reason = {
  pinned:'ピン留め', keyword_and_scope_match:'キーワードと範囲が一致', semantic_match:'意味が近い',
  scope_priority:'範囲を優先', context_budget_exceeded:'入力上限', jev_low_relevance:'関連性が低い',
  jev_not_evaluated:'関連性未評価', d1_low_relevance:'関連性が低い', d1_not_evaluated:'関連性未評価',
};

export function selectionQuery(id:string, rows:ChatMessage[], generation:Generation, sent?:Sent) {
  if (!id) return '';
  const run = generation.running ? generation.run : '';
  const params = new URLSearchParams();
  if (run) params.set('agent_run_id',run);
  const accepted = !sent || rows.some(row => row.session_id === id && row.role === 'user' &&
    (row.id === sent.id || row.client_message_id === sent.clientId || row.metadata?.client_message_id === sent.clientId));
  const last = rows.findLast(row => row.session_id === id && row.is_active_branch !== false && !row.deleted_at);
  // A new turn that hasn't reached history yet must not inherit a previous turn's sources.
  if (accepted && last?.role === 'assistant' && !last.metadata?.fork_source_message_id &&
      (!generation.running || run && run === last.metadata?.agent_run_id)) params.set('message_id',last.id);
  return params.toString();
}

type Selection = {id:string;query:string;data?:Projection;error?:string};
type Opened = {data:Projection;item:Reference;trigger:HTMLButtonElement;follow:boolean};
type Original = {request:Opened;content?:string;session?:string;error?:string};
type RecordReply = {success:boolean;memory:{
  id:string;status:string;scope_type:string;version:number;expires_at?:string|null;content:string;
}};

async function selection(id:string, query:string, signal:AbortSignal) {
  const payload = await api<Projection>(path(id)+'/memory-selection?'+query,{signal,cache:'no-store'});
  const params = new URLSearchParams(query);
  const binding = payload?.binding;
  if (payload?.success !== true || payload.status !== 'available' || binding?.session_id !== id ||
      binding.active_branch !== true || params.has('agent_run_id') && params.get('agent_run_id') !== binding.agent_run_id ||
      params.has('message_id') && params.get('message_id') !== binding.message_id) return;
  return payload;
}

async function original(request:Opened,id:string,query:string,signal:AbortSignal):Promise<Original> {
  const {item} = request;
  let memoryId:string;
  if ('memory_id' in item) memoryId = item.memory_id;
  else {
    // Recheck the tool reference on the active branch. Never follow the href
    // supplied with a tool result or show a cached excerpt as the original.
    const fresh = await selection(id,query,signal);
    const hit = fresh?.tool_recall?.items.find(row => row.ref_key === item.ref_key);
    if (!hit || !item.ref_key || hit.kind !== item.kind || hit.call_id !== item.call_id ||
        hit.source_id !== item.source_id || hit.version !== item.version)
      throw new ApiError(403,'参照先が変わりました。');
    if (hit.kind === 'conversation') {
      segment(hit.source_id);
      return {request,session:hit.source_id,content:hit.excerpt};
    }
    memoryId = hit.source_id;
  }
  const result = await api<RecordReply>('/api/memories/'+segment(memoryId),{signal,cache:'no-store'});
  const record = result?.memory;
  const expires = record?.expires_at;
  const expiry = expires == null ? Infinity : Date.parse(/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(expires) ? expires+'Z' : expires);
  if (result?.success !== true || record?.id !== memoryId || record.status !== 'active' ||
      !Number.isSafeInteger(item.version) || record.version !== item.version ||
      'memory_id' in item && record.scope_type !== item.scope ||
      !(expiry > Date.now()) || typeof record.content !== 'string')
    return {request,error:'記憶の版または有効状態が変わりました。原本を表示できません。'};
  return {request,content:record.content};
}

export function MemoryView(props:{
  id:string; rows:ChatMessage[]; generation:Generation; sent:Sent|undefined; revision:number;
  online:boolean; open:(session:string)=>void;
}) {
  const [process,setProcess] = createSignal(false);
  const [refresh,bump] = createSignal(0);
  const [answer,setAnswer] = createSignal<Selection>();
  const [request,setRequest] = createSignal<Opened>();
  const [record,setRecord] = createSignal<Original>();
  const [family,setFamily] = createSignal<'tools'|'automatic'>();
  let detail!:HTMLDivElement;
  const query = createMemo(() => props.online ? selectionQuery(props.id,props.rows,props.generation,props.sent) : '');
  const current = createMemo(() => query() && answer()?.id === props.id && answer()?.query === query() ? answer() : undefined);
  const data = createMemo(() => current()?.data);
  const tools = createMemo(() => family() ? family() === 'tools' :
    !data()?.observation?.items.length && !!data()?.tool_recall?.items.length);
  const opened = createMemo(() => request()?.data === data() ? request() : undefined);
  const result = createMemo(() => record()?.request === opened() ? record() : undefined);
  createEffect(result, value => {
    if (value) onSettled(() => {
      if (!detail?.isConnected || detail !== document.activeElement || !detail.parentElement) return;
      const pane = detail.parentElement.getBoundingClientRect();
      if (detail.getBoundingClientRect().bottom > pane.bottom) detail.scrollIntoView?.({block:'nearest'});
    });
  });
  const active = () => { const entry=opened();return entry ? referenceKey(entry.item) : undefined; };
  function show(item:Reference,trigger:HTMLButtonElement,follow=false) {
    const projection = data();
    if (!projection) return;
    setRequest({data:projection,item,trigger,follow});
    onSettled(() => {
      if (detail?.isConnected) {
        detail.focus({preventScroll:true});
        detail.scrollIntoView?.({block:'nearest'});
      }
    });
  }
  function dismiss() {
    const trigger = opened()?.trigger;
    setRequest(undefined);
    if (trigger?.isConnected) trigger.focus({preventScroll:true});
  }
  function choose(value:boolean) {
    setFamily(value?'tools':'automatic');
    setRequest(undefined);
  }
  createEffect(() => ({request:opened(),id:props.id,query:query()}), key => {
    setRecord(undefined);
    const target = key.request;
    if (!target || !key.query) return;
    const controller = new AbortController();
    const {signal} = controller;
    void original(target,key.id,key.query,signal).then(value => {
      if (signal.aborted || target !== opened()) return;
      setRecord(value);
      if (target.follow && value.session) props.open(value.session);
    }).catch(error => {
      if (signal.aborted || target !== opened()) return;
      if (error instanceof ApiError && [401,403,404].includes(error.status)) {
        setAnswer({id:key.id,query:key.query,error:'現在の権限で原本を読み込めませんでした。'});
        setRequest(undefined);
      } else setRecord({request:target,error:'原本を取得できませんでした。参照を更新して再試行してください。'});
    });
    return () => controller.abort();
  });
  createEffect(() => ({query:query(),id:props.id,revision:props.revision,refresh:refresh()}), (key, old) => {
    setRequest(undefined);
    if (key.id !== old?.id || key.query !== old.query) setFamily(undefined);
    if (!key.query) { setAnswer(undefined); return; }
    const controller = new AbortController();
    const signal = controller.signal;
    const get = async () => {
      try {
        const payload = await selection(key.id,key.query,signal);
        if (signal.aborted) return;
        setAnswer({id:key.id,query:key.query,...(payload && {data:payload})});
      } catch {
        if (!signal.aborted) setAnswer({id:key.id,query:key.query,error:'記憶の参照を取得できませんでした。'});
      }
    };
    const timer = old?.query === key.query && old.revision !== key.revision ? window.setTimeout(() => void get(),160) : undefined;
    if (timer === undefined) void get();
    return () => { controller.abort(); clearTimeout(timer); };
  });
  return <aside class={css.layout} aria-label="記憶可視化">
    <Show when={!process() && data()}>{projection =>
      <MemoryGraph data={projection()} tools={tools()} switch={choose} open={show} current={active()}/>}
    </Show>
    <div class={[style.memory,css.rail]}>
    <header><strong>記憶可視化</strong>
      <RefreshOnReturn blocked={!query()} run={() => bump(v => v+1)}/>
    </header>
    <div class={style.filters}>
      <button aria-pressed={!process() ? 'true':'false'} onClick={() => {setRequest(undefined);setProcess(false);}}>参照関係</button>
      <button aria-pressed={process() ? 'true':'false'} onClick={() => {setRequest(undefined);setProcess(true);}}>処理の流れ</button>
    </div>
    <Show when={current()?.error}><p role="alert">{current()?.error}</p></Show>
    <Show when={!data() && !current()?.error}><p role="status">
      {props.id && !props.online ? 'オフラインです' : !query() ? '参照した記憶なし' :
        current() ? 'この応答で表示できる記憶はありません。' : '記憶の参照を確認中…'}
    </p></Show>
    <Show when={opened()}>{entry =>
      <div ref={detail} tabindex="-1" class={css.detail} role="region" aria-label="参照した原本"
        onKeyDown={event => {
          if (event.key === 'Escape' && !event.isComposing && event.keyCode!==229) {
            event.preventDefault();event.stopPropagation();dismiss();
          }
        }}>
        <header><strong>{entry().item.title}</strong>
          <button onClick={dismiss} aria-label="原本を閉じる">閉じる</button></header>
        <small>{scopeLabel(entry().item)} {entry().item.version ? '・版 '+entry().item.version:''}</small>
        <small>{scoreLabel(entry().item)}</small>
        <Show when={result()} fallback={<p role="status">原本を読み込み中…</p>}>{loaded => <>
          <Show when={loaded().error}><p role="alert">{loaded().error}</p></Show>
          <p>{loaded().content}</p>
          <Show when={loaded().session}>{session =>
            <button class="outline" onClick={() => props.open(session())}>参照元の会話を開く</button>}
          </Show>
        </>}</Show>
      </div>}
    </Show>
    <Show when={data()}>{projection => <>
      <Show when={process()} fallback={<>
        <h3>応答に使った記憶</h3>
        <For each={projection().observation?.items.filter(item => item.selected)} fallback={<p>使用された記憶はありません。</p>}>
          {item => <button class={css.card} aria-label={item.title+'の詳細'} aria-pressed={active()===referenceKey(item)?'true':'false'}
            onClick={e => show(item,e.currentTarget)} onKeyDown={e => referenceKeyDown(e,item,show)}>
            <strong>{item.title}</strong><small>{scopeLabel(item)} ・ 版 {item.version}</small>
            <span>{item.excerpt}</span><small>{item.selection_reason && reason[item.selection_reason]}</small>
            <small>{scoreLabel(item)}</small></button>}
        </For>
        <Show when={projection().tool_recall?.items.length}><h3>ツールで参照した情報</h3>
          <For each={projection().tool_recall?.items}>{item =>
            <button class={css.card} aria-label={item.title} aria-pressed={active()===referenceKey(item)?'true':'false'}
              onClick={e => show(item,e.currentTarget,item.kind==='conversation')}
              onKeyDown={e => referenceKeyDown(e,item,(row,trigger) => show(row,trigger,item.kind==='conversation'))}>
              <strong>{item.title}</strong><span>{item.excerpt}</span><small>{scoreLabel(item)}</small>
            </button>}
          </For>
        </Show>
      </>}>
        <ol><For each={latestSteps(projection().observation?.history)} fallback={<li>処理記録はありません。</li>}>{step =>
          <li><strong>{stages[step.stage]} ・ {activity[step.status]}</strong><small>{engines[step.engine ?? ''] ?? ''}</small>
            <p>候補 {step.candidate_count ?? '—'}　採用 {step.selected_count ?? '—'}　除外 {step.excluded_count ?? '—'}</p>
          </li>}</For></ol>
        <For each={projection().observation?.items.filter(item => !item.selected)}>{item =>
          <button class={css.card} onClick={e => show(item,e.currentTarget)} onKeyDown={e => referenceKeyDown(e,item,show)}>
            {item.title} ・ {item.selection_reason ? reason[item.selection_reason] : '不採用'}
          </button>}</For>
      </Show>
    </>}</Show>
    </div>
  </aside>;
}
