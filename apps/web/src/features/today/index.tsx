import { Show } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { DayPlan } from '../../shell/Today';
import css from './today.module.css';

// edition:personal begin personal
import { createSignal, For } from 'solid-js';
import { message } from '../../platform';
import { Schedule } from '../../shell/Today';
import { NewChat } from '../work/Composer';
import { Replies } from '../apps/review/Replies';
import { outcome } from '../work/brief';
import { Resume, stopped, summary } from '../work/Status';
import { Skeleton } from '../work/Skeleton';
import type { ChatRow } from '../work/api';
import { Questions, type Context } from './Questions';
import { JobRow, Review } from './Review';
import { startsAt } from '../work/Time';
import { Diary } from './Diary';

function Activity(props:Context & {row:ChatRow}) {
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  let pending=false;
  async function again() {
    if (pending) return;
    pending=true;
    setBusy(true);
    setError('');
    try {
      const chat=await props.work.api.again(props.row.id);
      props.work.apply({type:'chat.changed',chat});
      await props.work.reload();
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy(false);}
  }
  return <article class={css.entry}>
    <Show when={!props.row.unavailable} fallback={<p class={css.sub}>この会話は開けません</p>}>
    <div class={css.activity}>
      <JobRow name={props.row.title} open={()=>props.screen.navigate('work',props.row.id)}
        result={[outcome(summary(props.row,props.work.paused())),
          props.row.status==='queued' && !(props.work.paused() ?? props.row.paused) &&
          props.row.waits_until && startsAt(props.row.waits_until)].filter(Boolean).join(' ')}/>
      <Show when={props.row.status==='failed' || stopped(props.row)}>
        <button class="outline" disabled={busy() || !props.screen.online} onClick={again}>{busy()?'再開中…':'続ける'}</button>
      </Show>
    </div>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    </Show>
  </article>;
}

function Dashboard(props:Context) {
  const day=()=>props.work.today();

  return <>
    <div>
      <Show when={!props.screen.online || props.work.error()}>
        <p role="alert">{day() && '前回の内容です。'}{!props.screen.online?'接続を待っています。':props.work.error()}
          <button class="outline" disabled={props.work.loading()} onClick={()=>props.work.reconnect()}>再試行</button></p>
      </Show>
      <Show when={day() || props.work.asks().length} fallback={<Show when={props.work.loading()}><Skeleton/></Show>}>
        <Questions {...props}/>
      </Show>
      <Show when={day()}><Review {...props}/></Show>
    </div>
    <div>
      <Show when={day()}>
        <section><h2>動いている</h2>
          <Show when={props.work.paused()}><Resume screen={props.screen}/></Show>
          <For each={day()?.running} keyed={row=>row.id} fallback={<p class={css.empty}>進行中の仕事はありません。</p>}>
            {row=><Activity {...props} row={row()}/>}
          </For>
        </section>
        <For each={['queued','failed'] as const}>{state=>
          <Show when={day()?.[state]?.length}>
            <section>
              <h2 class={state==='failed'?css.failure:undefined}>{state==='queued'?(props.work.paused()?'一時停止中':'空き待ち'):'止まっている'}</h2>
              <For each={day()?.[state]} keyed={row=>row.id}>{row=><Activity {...props} row={row()}/>}</For>
            </section>
          </Show>}
        </For>
      </Show>
      <Schedule taskRevision={props.work.taskRevision()}
        open={(id,project)=>props.screen.navigate('tasks',id,project)} online={props.screen.online}/>
      <Show when={day()}><Diary {...props}/></Show>
    </div>
  </>;
}

// edition:personal end personal

export default function Today(props:ScreenProps) {
  function move(e:KeyboardEvent) {
    if (e.defaultPrevented || e.isComposing || e.altKey || e.ctrlKey || e.metaKey ||
        !(e.target instanceof HTMLButtonElement || e.target instanceof HTMLAnchorElement)) return;
    const step=e.key==='ArrowRight' || e.key==='ArrowDown'?1:e.key==='ArrowLeft' || e.key==='ArrowUp'?-1:0;
    const group=e.target.closest('section');
    if (!step || !group || e.target.closest('dialog')) return;
    const controls=Array.from(group.querySelectorAll<HTMLElement>('button:enabled,a[href]'));
    const next=controls[controls.indexOf(e.target)+step];
    if (next) {e.preventDefault();next.focus();}
  }
  return <main class={css.page} aria-label="今日" onKeyDown={move}>
    <Show when={!props.work}>
      {/* edition:personal begin personal */}
      <Replies {...props}/>
      {/* edition:personal end personal */}
      <DayPlan open={(id,project)=>props.navigate('tasks',id,project)}/>
    </Show>
    {/* edition:personal begin personal */}
    <Show when={props.work} keyed>
      {work=><>
        <div class={css.start}><NewChat {...props} compact/></div>
        <div class={css.columns}><Dashboard work={work} screen={props}/></div>
      </>}
    </Show>
    {/* edition:personal end personal */}
  </main>;
}
