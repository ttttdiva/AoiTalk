import { createSignal, For, onSettled, Show } from 'solid-js';
import { chatTime } from './Time';
import { message, type ScreenProps } from '../../platform';
import { duration } from '../operations/domain';
import type { Schema } from './api';
import { side, type SideProps } from './Side';
import { displayName } from './Face';
import css from './Members.module.css';

type Turn = Schema['DidTurn'];
const states = {running:'作業中', done:'完了', failed:'失敗', cancelled:'停止', interrupted:'中断', limited:'利用枠の上限'};
const kinds = {start:'開始', tool:'道具', say:'発言', end:'終了'};

function Materials(props:{page:Schema['DidList']; screen:ScreenProps; closePreview:(()=>void)|undefined}) {
  const page=()=>props.page;
  return <Show when={page().skills?.length || page().learned?.length || page().memories?.length ||
    page().related_tasks?.length || page().lent_tools?.length}>
    <details class={css.materials} open={!props.closePreview}>
      <summary>この仕事の資料と道具</summary>
      <dl>
        <For each={(['skills','learned'] as const)}>{key=>
          <Show when={page()[key]?.length}>
            <dt>{key==='skills'?'渡したスキル':'残したスキル'}</dt>
            <dd><For each={page()[key]}>{skill=><button onClick={()=>{
              props.closePreview?.();
              props.screen.navigate('settings','assignees','skills~'+skill.id);
            }}>{skill.name}</button>}</For></dd>
          </Show>}
        </For>
        <Show when={page().memories?.length}>
          <dt>渡した記憶</dt>
          <dd><For each={page().memories} keyed={m=>m.id}>{memory=>
            <details>
              <summary>{[memory().title,memory().kind,memory().date].filter(Boolean).join(' · ') || '記憶を読む'}</summary>
              <p>{memory().text}</p>
            </details>}
          </For></dd>
        </Show>
        <Show when={page().related_tasks?.length}>
          <dt>関連するタスク</dt>
          <dd><For each={page().related_tasks}>{task=><button onClick={()=>{
            props.closePreview?.();
            side.open('task',task.id,{kind:'task',task_id:task.id,label:task.title});
          }}>{task.title}</button>}</For></dd>
        </Show>
        <Show when={page().lent_tools?.length}>
          <dt>貸した道具</dt><dd>{page().lent_tools?.join('、')}</dd>
        </Show>
      </dl>
    </details>
  </Show>;
}

export function Did(props:{screen:ScreenProps; chatId:string; memberId:string; closePreview?:()=>void}) {
  const [turns,setTurns] = createSignal<Turn[]>([]);
  const [first,setFirst] = createSignal<Schema['DidList']>();
  const [more,setMore] = createSignal(false);
  const [loading,setLoading] = createSignal(true);
  const [error,setError] = createSignal('');
  let active = true, pending = false, retryBefore:string|undefined;
  let timer:number|undefined;
  async function load(before?:string) {
    if (pending || !active) return;
    pending = true;
    clearTimeout(timer);
    setError('');
    retryBefore=before;
    setLoading(true);
    try {
      const page=await props.screen.work!.api.did(props.chatId,{
        member_id:props.memberId, ...(before && {before}), ...(props.closePreview && {limit:1}),
      });
      if (!active) return;
      if (!before) setFirst(page);
      const rows=page.turns??[];
      const existing=turns();
      const combined=before ? [...existing,...rows] : [...rows,...existing];
      const unique=[...new Map(combined.reverse().map(t=>[t.run_id,t])).values()].reverse();
      const latest=unique[0];
      setTurns(props.closePreview ? unique.slice(0,1) : unique);
      if (before || !existing.length) setMore(!!page.more && !!rows.length && rows.at(-1)?.run_id!==before);
      if (latest?.state==='running') timer=window.setTimeout(()=>void load(),5000);
    } catch(reason) {
      if (active) setError(message(reason));
    } finally {
      pending=false;
      if (active) setLoading(false);
    }
  }
  onSettled(()=>{
    void load();
    const update=()=>void load();
    window.addEventListener('online',update);
    return ()=>{active=false;clearTimeout(timer);window.removeEventListener('online',update);};
  });
  return <div class={css.record}>
    <Show when={first()}>{page=><Materials page={page()} screen={props.screen} closePreview={props.closePreview}/>}</Show>
    <Show when={!turns().length && !loading() && !error()}>この担当の作業記録はまだありません。</Show>
    <For each={turns()}>{turn=><section>
      <div class={css.meta}><time datetime={turn.started_at}>{chatTime(turn.started_at)}</time>
        <strong>{states[turn.state]}</strong>{turn.model}
        <Show when={duration(turn.started_at,turn.ended_at)}>{elapsed=><span>所要時間 {elapsed()}</span>}</Show>
      </div>
      <Show when={turn.usage?.length}><p>使用量　{turn.usage?.join(' · ')}</p></Show>
      <Show when={turn.reason}><p>{turn.reason}</p></Show>
      <For each={turn.lines}>{line=><div class={css.log} data-failed={line.ok?undefined:'true'}>
        <Show when={line.at}><time datetime={line.at!}>{chatTime(line.at!)}</time></Show>
        <b>{line.tool || kinds[line.kind]}</b> {line.what}
        <Show when={line.result}><details><summary>結果</summary>{line.result}</details></Show>
      </div>}</For>
    </section>}</For>
    <Show when={loading() && !turns().length}><span role="status">記録を読んでいます…</span></Show>
    <Show when={error()}><div role="alert">{error()}<button onClick={()=>load(retryBefore)}>再試行</button></div></Show>
    <Show when={!props.closePreview && more() && !error()}>
      <button disabled={loading()} onClick={()=>load(turns().at(-1)?.run_id)}>前の記録を読む</button>
    </Show>
  </div>;
}

export default function History(props:SideProps) {
  const id=()=>props.screen.route.section==='work' && props.screen.route.id;
  return <Show when={id()} keyed fallback={<p>チャット未選択</p>}>{chatId=>{
    const work=props.screen.work!;
    const member=()=>work.chat(chatId).members().find(m=>m.id===props.id);
    return <div class={css.history}>
      <strong>{displayName(member()?.handle??'',member()?.label)} がしたこと</strong>
      <Show when={member()?.chosen_by}><p>選ばれた理由　{member()?.chosen_by}</p></Show>
      <Did screen={props.screen} chatId={chatId} memberId={props.id}/>
    </div>;
  }}</Show>;
}
