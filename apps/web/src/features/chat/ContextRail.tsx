import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api, ApiError, message } from '../../platform';
import { path, segment } from './conversation';
import { persona } from '../../shell/persona';
import style from './chat.module.css';

type Row = {label:string;tokens?:number;status?:string;percentage?:number};
type Snapshot = {provider?:string;model?:string;input_tokens?:number;context_window_tokens?:number;
  remaining_tokens?:number;categories?:Row[];components?:Row[];requests?:Snapshot[];main?:Snapshot};
type Binding = {active_branch:boolean;message_id?:string;session_id:string;agent_run_id?:string};
type Context = {success:boolean;status:string;binding:Binding;snapshot?:Snapshot;
  capabilities?:{executed?:{name:string;reason:string}[]}};
type Run = {id:string;session_id:string;status:string;timeline?:{
  action:string;run_id:string;visibility?:string;display_status?:string;status?:string;tool_name?:string;actor_label?:string;
}[]};
type LinkedTask = {id:string; title:string; status:string; project_id:string; project_name:string};
type Tab = 'context'|'execution'|'tasks'|'state';
// Outfit and scene state belong to a character, so an agent conversation does not offer them.
const agentTabs: readonly Tab[] = ['context','execution','tasks'];
const tabLabels: Record<Tab, string> = {
  context: 'コンテキスト',
  execution: '実行',
  tasks: '関連タスク',
  state: '状態',
};
// The snapshot names the parts of a request in English.
const partLabels: Record<string,string> = {
  'System instructions':'システム指示', 'Current user message':'今回の発言', 'Conversation history':'会話の履歴',
  'Tool results':'ツールの結果', 'Native tool schemas':'ツールの定義', 'Tool hints':'ツールの案内',
  'Project context':'プロジェクトの情報', 'Dynamic context':'追加の情報', 'Session summary':'会話の要約',
  'Context memory':'記憶', 'Project details':'プロジェクトの詳細', 'Available team routing':'担当の振り分け',
  'Work Intelligence':'作業の状況', 'Active Project Knowledge':'プロジェクトの知識',
  'Accessible Knowledge':'参照できる知識', 'Project information / Docs':'プロジェクト情報・Docs',
  'Active task context':'作業中のタスク', 'Provider-managed context':'提供元が保持する文脈',
  'CLI native session':'CLIのセッション', 'Provider overhead / unattributed':'提供元の付加分・内訳不明',
};
const partStates: Record<string,string> = {active:'', deferred:'未読込', inactive:'未使用'};
const storageKey = 'aoitalk:chat-rail-tab';
// A conversation with a character has no runs or tasks: only its state and what the model was given.
const characterTabs: readonly Tab[] = ['state','context'];

export function ContextRail(props:{id:string;run:string;messageId:string;live:boolean;online:boolean;openTask:(id:string,project:string)=>void;
  character?:boolean|undefined;inspect?:(()=>void)|undefined}) {
  const shown = createMemo((): readonly Tab[] => props.character ? characterTabs : agentTabs);
  const [picked,setTab] = createSignal<Tab>(() => {
    try {
      const saved = sessionStorage.getItem(storageKey);
      if (saved==='context' || saved==='execution' || saved==='tasks' || saved==='state') return saved;
    } catch { /* Private mode. */ }
    return props.live?'execution':'context';
  });
  const tab = createMemo(() => shown().includes(picked()) ? picked() : shown()[0]!);
  const [revision,reload] = createSignal(0);
  const [record,setRecord] = createSignal<{context?:Context;run?:Run;tasks?:LinkedTask[];error?:string}>();
  const snapshot = createMemo(() => record()?.context?.snapshot);
  const [request,setRequest] = createSignal(-1);
  const current = createMemo(() => snapshot()?.requests?.[request()] ?? snapshot()?.main ?? snapshot());
  function choose(value:Tab) {
    setTab(value);
    try { sessionStorage.setItem(storageKey,value); } catch { /* Private mode. */ }
  }
  createEffect(() => ({id:props.id,online:props.online,live:props.live,messageId:props.messageId,
    run:props.run,tab:tab(),revision:revision()}),key => {
    setRecord(undefined);
    setRequest(-1);
    if (key.tab === 'state' || !key.id || !key.online || (key.tab === 'execution' ? !key.run : key.tab === 'context' && !key.messageId)) {
      setRecord({});
      return;
    }
    const controller = new AbortController();
    const options = {signal:controller.signal,cache:'no-store' as const};
    let timer:number|undefined;
    async function read() {
      try {
        if (key.tab === 'tasks') {
          const data = await api<{tasks:LinkedTask[]}>(path(key.id)+'/related-tasks',options);
          if (controller.signal.aborted) return;
          if (!Array.isArray(data.tasks)) throw new ApiError(502,'関連タスクを読み取れません。');
          setRecord({tasks:data.tasks});
        } else if (key.tab === 'context') {
          const data = await api<Context>(path(key.id)+'/context-snapshot',options);
          if (controller.signal.aborted) return;
          const binding = data?.binding;
          if (!data.success || data.status!=='available' || !binding?.active_branch ||
              binding.session_id!==key.id || binding.message_id!==key.messageId ||
              (key.run && binding.agent_run_id!==key.run)) setRecord({});
          else setRecord({context:data});
        } else {
          const data = await api<{success:boolean;agent_run:Run}>('/api/agent-runs/'+segment(key.run)+
            '?include_events=false&include_tool_calls=false&include_timeline=true',options);
          if (controller.signal.aborted) return;
          const run = data?.agent_run;
          if (!data.success || run?.session_id!==key.id || run.id!==key.run)
            throw new ApiError(409,'この会話の実行を確認できません。');
          setRecord({run});
          if (key.live && !document.hidden) timer = window.setTimeout(() => void read(),2500);
        }
      } catch (reason) { if (!controller.signal.aborted) setRecord({error:message(reason)}); }
    }
    void read();
    return () => {controller.abort();clearTimeout(timer);};
  });
  return <aside class={style.memory} aria-label="会話の詳細">
    <header>
      <div role="tablist" aria-label="会話の情報" onKeyDown={event => {
        if (event.defaultPrevented || event.isComposing || event.keyCode===229 || event.altKey || event.ctrlKey || event.metaKey ||
          !['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
        event.preventDefault();
        const offset = event.key === 'ArrowLeft' ? -1 : 1;
        const next = event.key === 'Home' ? shown()[0]! : event.key === 'End' ? shown().at(-1)! :
          shown()[(shown().indexOf(tab())+offset+shown().length)%shown().length]!;
        choose(next);
        event.currentTarget.querySelector<HTMLButtonElement>('#chat-rail-'+next)?.focus();
      }}>
        <For each={shown()}>{item =>
          <button role="tab" id={'chat-rail-'+item} aria-controls="chat-rail-content"
            aria-selected={tab()===item?'true':'false'} tabindex={tab()===item?0:-1}
            onClick={() => choose(item)}>{tabLabels[item]}</button>}
        </For>
      </div>
      <RefreshOnReturn blocked={!props.online} run={() => reload(n => n+1)}/>
    </header>
    <div id="chat-rail-content" role="tabpanel" aria-labelledby={'chat-rail-'+tab()}>
      <Show when={tab() === 'state'} fallback={<>
      <Show when={!record()}><p role="status">確認中…</p></Show>
      <Show when={record()?.error}><p role="alert">{record()?.error}</p></Show>
      <Show when={record()?.tasks}>{tasks =>
        <For each={tasks()} fallback={<p>閲覧できる関連タスクはありません。</p>}>{task =>
          <button class={style.relatedTask} onClick={() => props.openTask(task.id,task.project_id)}>
            <strong>{task.title}</strong><small>{task.project_name}　{task.status}</small>
          </button>}
        </For>}
      </Show>
      <Show when={record() && !record()?.tasks && !record()?.error && !current() && !record()?.run}>
        <p>{!props.id ? '会話なし' : props.online?'この応答で表示できる情報はありません。':'オフラインです。'}</p>
      </Show>
      <Show when={current()}>{data => <>
        <Show when={snapshot()?.requests?.length}>
          <Choice label="モデルへのリクエスト" value={String(request())} onChange={value=>setRequest(Number(value))}
            options={[{value:'-1',label:'メイン'}, ...(snapshot()?.requests ?? [])
              .map((_,index)=>({value:String(index),label:'リクエスト '+(index+1)}))]}/>
        </Show>
        <h3>{[data().provider,data().model].filter(Boolean).join(' / ') || '入力の内訳'}</h3>
        <p>入力 {data().input_tokens ?? '—'} / {data().context_window_tokens ?? '—'} トークン</p>
        <Show when={(data().context_window_tokens ?? 0)>0 && typeof data().input_tokens==='number'}>
          <progress aria-label="入力トークン使用量" value={data().input_tokens ?? 0} max={data().context_window_tokens}/>
        </Show>
        <ul><For each={data().categories ?? data().components}>{category =>
          <li>{partLabels[category.label] ?? category.label} ・ {category.tokens ?? '—'} <small>{partStates[category.status ?? ''] ?? category.status}</small></li>}
        </For></ul>
        <For each={record()?.context?.capabilities?.executed}>{tool =>
          <p>{tool.name} ・ {tool.reason}</p>}</For>
      </>}</Show>
      <Show when={record()?.run}>{run => <>
        <h3>{run().status}</h3>
        <ol><For each={run().timeline?.filter(row => row.run_id===run().id && row.visibility!=='audit')}>
          {entry => <li><strong>{entry.tool_name || entry.action}</strong>
            <small>{entry.actor_label} {entry.display_status || entry.status}</small></li>}
        </For></ol>
      </>}</Show>
      </>}>
        <Show when={!!props.id && !!props.inspect}>
          <button class={style.inspect} onClick={() => props.inspect?.()}><Icon name="memories"/>記憶・感情・関係を見る</button>
        </Show>
        <persona.StatePanel id={props.id} online={props.online} revision={revision()} messageId={props.messageId} />
      </Show>
    </div>
  </aside>;
}
