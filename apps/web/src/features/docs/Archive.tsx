import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { search } from './api';
import { clipHistory, statuses, type Job } from './clip';
import { ClipPanel, IntakeResults } from './ClipPanel';
import { MeetingImport } from './MeetingImport';
import { formatTime, type Match } from './model';
import type { Library } from './Library';
import { createRequest } from './resources';
import s from './library.module.css';

function matches(job:Job, text:string) {
  const terms = [job.title, statuses[job.status], job.error, job.id, formatTime(job.created)];
  for (const record of job.routed) {
    if (record && typeof record==='object' && 'destination_label' in record && typeof record.destination_label==='string')
      terms.push(record.destination_label);
  }
  return terms.some(value=>value.normalize('NFKC').toLowerCase().includes(text));
}

export function Archive(props:{library:Library}) {
  const {screen,request,tab} = untrack(()=>props.library);
  const clips = () => tab()==='clips';
  const [importing, setImporting] = createSignal(false);
  const [limit,setLimit] = createSignal(40);
  const jobs = createRequest<Job[]>();
  const minutes = createRequest<{rows:Match[]; more:boolean}>();
  const state = () => clips() ? jobs.state() : minutes.state();
  const filtered = createMemo(()=>{
    const query = request().text.normalize('NFKC').toLowerCase();
    return jobs.state().value?.filter(job=>!query || matches(job,query));
  });
  let trigger!:HTMLButtonElement;
  function close() {
    setImporting(false);
    onSettled(()=>trigger.focus());
    if (clips()) refresh();
  }
  function open(id:string) {
    setImporting(false);
    screen.navigate('docs',id);
  }
  function refresh(count=limit()) {
    if (!screen.online) return;
    if (clips()) {
      const actor = screen.user?.id;
      if (actor) void jobs.run(signal=>clipHistory(actor,signal),true);
    } else {
      setLimit(count);
      const text = request().text;
      void minutes.run(async signal=>{
        const groups = await Promise.all(['meeting_minutes','meeting'].map(tag=>search(text,tag,null,count,signal)));
        return {rows:[...new Map(groups.flat().map(row=>[row.id,row])).values()], more:groups.some(rows=>rows.length===count)};
      });
    }
  }
  createEffect(()=>({online:screen.online, tab:tab(), query:clips()?null:request(), actor:screen.user?.id}),({online})=>{
    jobs.clear();
    minutes.clear();
    if (!online) return;
    untrack(()=>refresh(40));
  });
  createEffect(()=>screen.online && clips() && !jobs.state().loading && jobs.state().value?.some(job=>job.status==='queued'||job.status==='running'), active=>{
    if (!active) return;
    const timer=window.setTimeout(()=>refresh(),10000);
    return ()=>clearTimeout(timer);
  });
  return <section class={s.archive} aria-label={clips()?'クリップ':'議事録'}>
    <div class={s.tools}>
      <span>{!screen.online ? 'オフライン' : clips() ? '直近50件の取り込み' : '議事録と議事メモ'}</span>
      <RefreshOnReturn blocked={!screen.online || state().loading} run={()=>refresh()}/>
      <button ref={trigger} class="primary" onClick={()=>setImporting(true)} disabled={!screen.online || !screen.user?.id || importing()}>
        {clips()?'クリップを取り込む':'議事録を取り込む'}
      </button>
    </div>
    <Show when={state().loading && !state().value}><p role="status">読み込み中…</p></Show>
    <Show when={state().error}><p role="alert">{state().value?'前回の一覧を表示しています。':''}{state().error}</p>
      <button class="outline" disabled={!screen.online} onClick={()=>refresh()}>再試行</button>
    </Show>
    <Show when={!clips() && minutes.state().value}>{data=>
      <ul class={s.rows}>
        <For each={data().rows} fallback={<li role="status">{request().text?'一致する議事録がありません。':'議事録はまだありません。'}</li>}>{row=>
          <li><button class={s.row} onClick={()=>open(row.id)}>
            <strong>{row.title}</strong>
            <Show when={row.parent_title}><small>{row.parent_title}</small></Show>
          </button></li>}
        </For>
        <Show when={data().more && limit()<100}><li>
          <button class="outline" disabled={!screen.online} onClick={()=>refresh(Math.min(100,limit()+40))}>さらに表示</button>
        </li></Show>
      </ul>}
    </Show>
    <Show when={clips() && filtered()}>{rows=>
      <ul class={s.rows}>
        <For each={rows()} fallback={<li role="status">{request().text?'一致するクリップがありません。':'取り込み履歴はまだありません。'}</li>}>{job=>{
          const summary = () => [statuses[job.status],formatTime(job.created)].join('　');
          return <li>
            <Show when={job.destination} fallback={<span>{job.title && <strong>{job.title} </strong>}{summary()}</span>}>
              <button class={s.row} onClick={()=>open(job.destination)}>
                <strong>{job.title || '保存先を開く'}</strong><small>{summary()}</small>
              </button>
            </Show>
            <Show when={job.error}><p>{job.error}</p></Show>
            <Show when={job.routed.length}>
              {IntakeResults && <IntakeResults records={job.routed} leave={()=>true}/>}
            </Show>
          </li>;
        }}</For>
      </ul>}
    </Show>
    <Show when={importing() && screen.user?.id} keyed>{actor=>
      <Show when={clips()} fallback={<MeetingImport screen={screen} initial={null} close={close} done={open}/>}>
        <ClipPanel screen={screen} actor={actor} target={null} close={close} open={open}/>
      </Show>}
    </Show>
  </section>;
}
