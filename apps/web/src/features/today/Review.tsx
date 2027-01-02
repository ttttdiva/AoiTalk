import { createMemo, For, Show } from 'solid-js';
import { brief, outcome } from '../work/brief';
import type { Context } from './Questions';
import css from './today.module.css';

export function JobRow(props:{name:string;result:string;open:()=>void}) {
  return <button class={css.job} onClick={()=>props.open()}>
    <strong>{brief(props.name)}</strong>
    <Show when={props.result}><span>{props.result}</span></Show>
  </button>;
}

export function Review(props:Context) {
  const rows=createMemo(()=>{
    const day=props.work.today();
    if (!day) return [];
    const excluded=new Set([...day.running,...day.queued,...day.failed].map(r=>r.id));
    for (const q of props.work.asks()) excluded.add(q.chat_id);
    for (const chat of props.work.chats()) if (chat.status!=='done') excluded.add(chat.id);
    return day.look.filter(row=>{
      if (excluded.has(row.chat_id)) return false;
      excluded.add(row.chat_id);
      return true;
    });
  });
  return <section>
    <h2>見てほしい</h2>
    <For each={rows()} keyed={r=>r.chat_id} fallback={<p class={css.empty}>新しい報告はありません。</p>}>{row=>
      <article class={css.entry}>
        <JobRow name={row().title} result={outcome(row().summary,...row().made.map(m=>m.summary),
          props.work.chats().find(c=>c.id===row().chat_id)?.line)}
          open={()=>props.screen.navigate('work',row().chat_id)}/>
      </article>}
    </For>
  </section>;
}
